"""Window-level features from CSI amplitude.

Only amplitude is used (phase on ESP32 has uncorrected timing/CFO offsets).
Per packet the 52 subcarrier amplitudes are divided by their mean to cancel
AGC/gain jitter; features describe (a) the static multipath fingerprint,
(b) how much the channel fluctuates, (c) in which frequency band (breathing,
fidgeting, walking), (d) how coherent the fluctuation is, and (e) RSSI.
"""
from __future__ import annotations
import numpy as np

FS = 20.0                                          # resampling rate for spectra
BANDS = ((0.1, 0.5), (0.5, 2.0), (2.0, 6.0), (6.0, 10.0))   # Hz

NAMES = (
    [f"static_{i}" for i in range(13)]
    + ["std_mean", "std_med", "std_p90", "std_max"]
    + [f"std_g{i}" for i in range(4)]
    + ["mi_mean", "mi_med"]
    + [f"bp_abs_{i}" for i in range(4)] + [f"bp_rel_{i}" for i in range(4)]
    + ["pc1", "pc2", "n90"]
    + ["rssi_mean", "rssi_std", "rssi_ptp", "gain_std"]
)

# scale-like features are log-transformed so a per-session baseline can be removed by subtraction
LOG_IDX = [i for i, n in enumerate(NAMES) if n.startswith(("std_", "mi_", "rssi_std", "rssi_ptp", "gain_std"))]


def prepare(amp: np.ndarray):
    """Clip glitches (10 robust sigmas) and remove per-packet gain."""
    med = np.median(amp, axis=0)
    mad = np.maximum(np.median(np.abs(amp - med), axis=0) * 1.4826, 0.01 * med + 1e-3)
    amp = np.clip(amp, med - 10 * mad, med + 10 * mad)
    g = amp.mean(axis=1, keepdims=True) + 1e-6
    return amp / g, g[:, 0]


def node_features(t, rssi, amp, fs: float = FS, min_packets: int = 30):
    """t: (T,) seconds, rssi: (T,), amp: (T,52). Returns float32 vector or None."""
    T = len(t)
    if T < min_packets or t[-1] - t[0] < 2.0:
        return None
    an, g = prepare(np.asarray(amp, np.float32))
    f: list[float] = []
    f += list(an.mean(0).reshape(13, 4).mean(1))                      # static fingerprint
    sd = an.std(0)
    f += [sd.mean(), np.median(sd), np.percentile(sd, 90), sd.max()]  # fluctuation level
    f += list(sd.reshape(4, 13).mean(1))
    d = np.abs(np.diff(an, axis=0)).mean(1)                           # motion index
    f += [d.mean(), np.median(d)]
    # spectrum: resample each subcarrier to a uniform grid, average the PSDs
    n = int((t[-1] - t[0]) * fs)
    if n < 16:
        return None
    grid = t[0] + np.arange(n) / fs
    xr = np.stack([np.interp(grid, t, an[:, j]) for j in range(an.shape[1])], 1)
    xr -= xr.mean(0)
    w = np.hanning(n)
    spec = np.abs(np.fft.rfft(xr * w[:, None], axis=0)) ** 2
    psd = spec.mean(1) / (fs * (w ** 2).sum())
    fr = np.fft.rfftfreq(n, 1 / fs)
    df = fr[1] - fr[0]
    tot = psd[fr >= BANDS[0][0]].sum() * df + 1e-12
    bp = [psd[(fr >= lo) & (fr < hi)].sum() * df for lo, hi in BANDS]
    f += [np.log10(b + 1e-9) for b in bp] + [b / tot for b in bp]
    # coherence of the fluctuation across subcarriers
    s = np.linalg.svd(an - an.mean(0), compute_uv=False) ** 2
    cs = np.cumsum(s) / (s.sum() + 1e-12)
    f += [s[0] / (s.sum() + 1e-12), s[1] / (s.sum() + 1e-12), float(np.searchsorted(cs, 0.9) + 1)]
    r = np.asarray(rssi, np.float32)
    f += [r.mean(), r.std(), np.ptp(r), np.std(np.log(g))]
    v = np.asarray(f, np.float64)
    v[LOG_IDX] = np.log(np.maximum(v[LOG_IDX], 0) + 1e-4)
    return v.astype(np.float32)


def room_vector(windows: dict):
    """windows: {node_id: (t, rssi, amp)} -> (vector, names) or None if any node fails."""
    parts, names = [], []
    for nid in sorted(windows):
        v = node_features(*windows[nid])
        if v is None:
            return None
        parts.append(v)
        names += [f"n{nid}:{k}" for k in NAMES]
    return np.concatenate(parts), names
