"""Shared feature definitions: used by the live server, the dataset step and the public-data import, so they can never drift apart.

Per 1-second window and per sensor (FIELDS, in this order):
  n_pkts      packets in the second
  rssi_mean   mean RSSI (dBm)               rssi_std   RSSI standard deviation
  csi_mean    mean CSI amplitude            csi_var    temporal variance per subcarrier, averaged over the 52 subcarriers
  csi_vmed    ... median over subcarriers   csi_vp90   ... 90th percentile over subcarriers (a few strongly disturbed subcarriers)
  csi_dif     mean |amplitude(t) - amplitude(t-1)| over subcarriers (frame-to-frame change, a Doppler / motion proxy)
  csi_rng     mean (max - min) amplitude over subcarriers

Baseline normalisation ("change versus THIS room when it is empty"):
  rssi_mean -> dB difference to the empty-room median;   every other level/variability feature -> log(value / empty-room median)
This makes data from another room, chip or distance comparable, because only the change from the empty state is kept.
"""
import numpy as np

FIELDS = ("n_pkts", "rssi_mean", "rssi_std", "csi_mean", "csi_var", "csi_vmed", "csi_vp90", "csi_dif", "csi_rng")
ROLL = ("rssi_mean", "csi_mean", "csi_var", "csi_vmed", "csi_vp90", "csi_dif", "csi_rng")   # get rolling mean / std over --win seconds
WIN2 = 30      # long rolling window (seconds): steadier view of how many people are there; features <field>_m30 (mean) and <field>_s30 (std)
LOGF = ("rssi_std", "csi_mean", "csi_var", "csi_vmed", "csi_vp90", "csi_dif", "csi_rng")    # normalised as log ratio
BASE_FIELDS = ("rssi_mean",) + LOGF


def window_features(rssi, amps):
    """rssi: list of n ints, amps: list of n lists (52 amplitudes) -> list in FIELDS order (n_pkts first)."""
    n = len(rssi)
    if n == 0:
        return [0] + [None] * (len(FIELDS) - 1)
    r = np.asarray(rssi, float)
    A = np.asarray(amps, float)
    if n > 1:
        v = A.var(axis=0)
        dif = float(np.abs(np.diff(A, axis=0)).mean())
        rng = float((A.max(axis=0) - A.min(axis=0)).mean())
        rs = float(r.std())
    else:
        v, dif, rng, rs = np.zeros(A.shape[1]), 0.0, 0.0, 0.0
    return [n, float(r.mean()), rs, float(A.mean()), float(v.mean()), float(np.median(v)),
            float(np.percentile(v, 90)), dif, rng]


def _eps(med):
    return 0.1 * abs(med) + 1e-3


def baseline_from_df(df, nodes):
    """median of every feature over the (empty-room) rows -> {"n1": {field: median}, ...}"""
    out = {}
    for k in nodes:
        out[f"n{k}"] = {f: float(df[f"{f}_n{k}"].median()) for f in BASE_FIELDS if f"{f}_n{k}" in df.columns}
    return out


def normalize_df(df, base, nodes):
    """returns a copy; the raw value of every normalised column is kept as raw_<column>"""
    df = df.copy()
    for k in nodes:
        b = base[f"n{k}"]
        for f, med in b.items():
            c = f"{f}_n{k}"
            if c not in df.columns:
                continue
            df[f"raw_{c}"] = df[c]
            df[c] = df[c] - med if f == "rssi_mean" else np.log((df[c] + _eps(med)) / (med + _eps(med)))
    return df


def normalize_row(feat, base):
    """feat: {"rssi_mean_n1": x, ...} (live row) -> normalised copy"""
    out = dict(feat)
    for key, v in feat.items():
        for f in BASE_FIELDS:
            if key.startswith(f + "_n") and key[len(f) + 2:].isdigit():
                med = base.get("n" + key[len(f) + 2:], {}).get(f)
                if med is not None and v is not None:
                    out[key] = v - med if f == "rssi_mean" else float(np.log((v + _eps(med)) / (med + _eps(med))))
    return out


# ---------------- serial frame parsing + validation (shared by the server and the tests) ----------------
N_SUB = 52
MAX_AMP = 256.0          # int8 I/Q pairs: hypot(127, 127) = 179.6, so anything above is corruption


def parse_frame(line):
    """One firmware line  D,seq,ms,rssi,noise,channel,a0..a51  ->  (frame dict, None) or (None, reason).
    Strict: exact field count, all numeric, plausible RSSI / channel, every amplitude finite and in [0, MAX_AMP], not all zero.
    (Lines that merged, were cut, or had a byte corrupted by the serial link are rejected, never half-used.)"""
    f = line.split(",")
    if len(f) != 6 + N_SUB:
        return None, "field_count"
    try:
        seq, ms, rssi, noise, ch = (int(x) for x in f[1:6])
        amps = [float(x) for x in f[6:]]
    except ValueError:
        return None, "not_numeric"
    if not -100 <= rssi <= -1:
        return None, "rssi_range"
    if not 1 <= ch <= 14:
        return None, "channel"
    if not all(0.0 <= a <= MAX_AMP for a in amps):          # also rejects NaN / inf
        return None, "amp_range"
    if max(amps) == 0.0:
        return None, "all_zero"
    return {"seq": seq, "ms": ms, "rssi": rssi, "noise": noise, "ch": ch, "amps": amps}, None


class LinkStats:
    """Per-sensor capture health: valid / rejected lines (by reason), lost frames from sequence gaps, firmware resets,
    inter-frame interval, channel."""

    def __init__(self):
        self.reset_totals()
        self.last_seq = self.last_ms = None
        self.dts = []

    def reset_totals(self):
        self.frames = self.bad = self.lost = self.dups = self.resets = 0
        self.reasons = {}
        self.ch = self.noise = None

    def new_connection(self):            # board was reset / port reopened: sequence restarts
        self.last_seq = self.last_ms = None

    def bad_line(self, reason):
        self.bad += 1
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def accept(self, fr):
        """returns False if the frame is a duplicate / out of order (must be dropped)"""
        seq, ms = fr["seq"], fr["ms"]
        if self.last_seq is not None:
            d = seq - self.last_seq
            if d == 1:
                pass
            elif 1 < d <= 2000:
                self.lost += d - 1                       # frames the firmware numbered but we never received
            elif -5 <= d <= 0 and ms >= self.last_ms:     # same / slightly older frame again
                self.dups += 1
                self.bad_line("duplicate_or_out_of_order")
                return False
            else:                                        # big jump either way: board rebooted
                self.resets += 1
                self.last_ms = None
            if self.last_ms is not None and 0 < ms - self.last_ms < 5000:
                self.dts.append(ms - self.last_ms)
                del self.dts[:-60]
        self.last_seq, self.last_ms = seq, ms
        self.ch, self.noise = fr["ch"], fr["noise"]
        self.frames += 1
        return True

    def summary(self):
        tot = self.frames + self.lost
        dts = sorted(self.dts)
        return {"frames": self.frames, "bad": self.bad, "lost": self.lost, "dups": self.dups, "resets": self.resets,
                "loss_pct": round(100.0 * self.lost / tot, 1) if tot else 0.0, "reasons": dict(self.reasons),
                "dt_ms": dts[len(dts) // 2] if dts else None, "ch": self.ch, "noise": self.noise}


# ---------------- which data source a sheet belongs to ----------------
EXTERNAL_PREFIXES = ("sheet_wicount_", "sheet_radiopoints_")      # public datasets converted by import_*.py; everything else = your sensors


def is_external(name):
    return name.startswith(EXTERNAL_PREFIXES)


def source_group(name):
    """own sheets -> 'own'; WiCount -> 'wicount'; RadioPoints -> one group per room (each room has its own empty baseline)"""
    if name.startswith("sheet_wicount_"):
        return "wicount"
    if name.startswith("sheet_radiopoints_"):
        return "rp_" + name.split("_")[2]
    return "own"
