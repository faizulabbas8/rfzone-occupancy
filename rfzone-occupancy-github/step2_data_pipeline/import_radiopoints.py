#!/usr/bin/env python3
"""Convert the public RadioPoints WiFi-CrowdCounting dataset (Intel 5300 CSI, 0-8 people, three rooms) into this project's sheet format.

  .venv/bin/python -I step2_data_pipeline/import_radiopoints.py [--download] [--src data/external/radiopoints/download] [--out data/external/radiopoints/raw]

Source: https://github.com/RadioPoints/Device-free_RF_Human_Sensing_Datasets/tree/master/WiFi-CrowdCounting
  Di Domenico et al., WiMob 2016 (10.1109/WiMOB.2016.7763227) and WPA 2016 (10.1145/2935651.2935657). Repository licence: GPL-3.0; the README
  also says "non-commercial research, cite the papers": check this before commercial use.
Files RoomA|B|C/<n>p are raw logs of the Linux 802.11n CSI Tool: records of  [len:2 big-endian][code:1 = 0xBB][payload], payload =
  timestamp_low(4,us) bfee_count(2) reserved(2) Nrx Ntx rssi_a rssi_b rssi_c noise agc antenna_sel len(2) fake_rate(2) + packed CSI
  (30 subcarriers x Nrx x Ntx complex, 8-bit I and Q). Decoded exactly as read_bf_file.m does.
Per frame: amplitude per subcarrier = mean |CSI| over all rx/tx streams (30 values, not 52: the Intel 5300 reports 30 groups);
RSSI = total of the 3 antennas minus AGC and 44 dB. Frames are thinned to ~10 Hz and summarised per second with the same
csi_features.window_features the live server uses. Amplitude units differ from the ESP32 (raw int8 scale), so mix this data with
others using 'Adapt to my room' (relative features), not raw.
Records whose antenna layout differs from the file's majority layout are dropped and counted.
"""
import argparse, os, struct, sys
from collections import Counter
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from csi_features import FIELDS, window_features

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--src", default=os.path.join(HERE, "..", "data", "external", "radiopoints", "download"))
ap.add_argument("--out", default=os.path.join(HERE, "..", "data", "external", "radiopoints", "raw"))
ap.add_argument("--target-hz", type=float, default=10.0)
ap.add_argument("--min-pkts", type=int, default=5)
ap.add_argument("--download", action="store_true", help="fetch the 26 files (about 87 MB) from GitHub into --src first if they are missing")
a = ap.parse_args()

if a.download:
    import urllib.request
    base = "https://raw.githubusercontent.com/RadioPoints/Device-free_RF_Human_Sensing_Datasets/master/WiFi-CrowdCounting"
    for room, top in (("RoomA", 8), ("RoomB", 7), ("RoomC", 8)):
        os.makedirs(os.path.join(a.src, room), exist_ok=True)
        for n in range(top + 1):
            dst = os.path.join(a.src, room, f"{n}p")
            if not os.path.exists(dst):
                print("downloading", room, f"{n}p", flush=True)
                urllib.request.urlretrieve(f"{base}/{room}/{n}p", dst)


def read_records(path):
    """-> list of (ts_us_low, nrx, ntx, rssi(3), noise, agc, payload_bytes) for every valid CSI record; and #skipped"""
    b = open(path, "rb").read()
    i, recs, skipped = 0, [], 0
    while i + 3 <= len(b):
        fl = struct.unpack(">H", b[i:i + 2])[0]
        if i + 2 + fl > len(b):
            break                                              # truncated last record
        code, p = b[i + 2], b[i + 3:i + 2 + fl]
        i += 2 + fl
        if code != 187 or len(p) < 20:
            skipped += 1; continue
        nrx, ntx = p[8], p[9]
        if not (1 <= nrx <= 3 and 1 <= ntx <= 3):
            skipped += 1; continue
        need = (30 * (nrx * ntx * 16 + 3) + 7) // 8
        if struct.unpack("<H", p[16:18])[0] != need or len(p) < 20 + need:
            skipped += 1; continue
        recs.append((struct.unpack("<I", p[0:4])[0], nrx, ntx, (p[10], p[11], p[12]), p[14], p[20:20 + need]))
    return recs, skipped


def decode_csi(payloads, nrx, ntx):
    """vectorised read_bf_file.m: payloads (N x need bytes) -> complex array N x 30 x nrx x ntx"""
    N, need = len(payloads), len(payloads[0])
    B = np.zeros((N, need + 3), np.int64)
    B[:, :need] = np.frombuffer(b"".join(payloads), np.uint8).reshape(N, need)
    s = np.arange(30)[:, None]; pair = np.arange(nrx * ntx)[None, :]
    idx = 3 * (s + 1) + 16 * (s * nrx * ntx + pair)                         # bit offset of each real part; imag is 8 bits later
    def val(off):
        j, rem = off // 8, off % 8
        v = ((B[:, j] >> rem) | (B[:, j + 1] << (8 - rem))) & 0xFF
        return np.where(v > 127, v - 256, v)
    return (val(idx) + 1j * val(idx + 8)).reshape(N, 30, nrx, ntx)


os.makedirs(a.out, exist_ok=True)
total = 0
for room in sorted(d for d in os.listdir(a.src) if d.startswith("Room")):
    for fn in sorted(os.listdir(os.path.join(a.src, room))):
        if not fn.endswith("p") or not fn[:-1].isdigit():
            continue
        people = int(fn[:-1]); label = "empty" if people == 0 else ("1_person" if people == 1 else f"{people}_people")
        recs, skipped = read_records(os.path.join(a.src, room, fn))
        shape = Counter((r[1], r[2]) for r in recs).most_common(1)[0][0] if recs else None
        keep = [r for r in recs if (r[1], r[2]) == shape]
        dropped = len(recs) - len(keep)
        if len(keep) < 100:
            print(f"{room}/{fn}: too few valid records ({len(keep)}), skipped"); continue
        amp = np.abs(decode_csi([r[5] for r in keep], *shape)).mean(axis=(2, 3))          # N x 30
        ts = np.array([r[0] for r in keep], np.int64)
        dt = np.diff(ts); dt[dt < 0] += 2 ** 32                                          # 32-bit microsecond counter wraps
        t = np.concatenate([[0], np.cumsum(dt)]) / 1e6
        rssi = np.empty(len(keep))
        for n_, r in enumerate(keep):
            lin = sum(10 ** (x / 10) for x in r[3] if x)
            rssi[n_] = 10 * np.log10(lin) - 44 - r[4] if lin > 0 else np.nan
        ok = ~np.isnan(rssi)
        t, amp, rssi = t[ok], amp[ok], rssi[ok]
        k = max(1, int(round(len(t) / max(t[-1], 1e-6) / a.target_hz)))                  # thin to about target_hz
        t, amp, rssi = t[::k], amp[::k], rssi[::k]
        sec = t.astype(int)
        rows = []
        for s in np.unique(sec)[1:-1]:                                                    # drop partial first / last second
            m = sec == s; n = int(m.sum())
            if n < 2:
                continue
            f = window_features(rssi[m], amp[m])
            rows.append([f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}", label, f[0], round(f[1], 1)] + [round(x, 3) for x in f[2:]] +
                        [people, int(n >= a.min_pkts), "" if n >= a.min_pkts else "few packets"])
        out = pd.DataFrame(rows, columns=["time", "label"] + [f"{c}_n1" for c in FIELDS] + ["people", "quality", "note"])
        path = os.path.join(a.out, f"sheet_radiopoints_{room}_{people}p.csv")
        out.to_csv(path, index=False); total += len(out)
        print(f"{room}/{fn}: {people} people | {len(keep)} frames ({dropped} other-layout, {skipped} unreadable) {shape} | thin x{k} | "
              f"{len(out)} s | rssi {out.rssi_mean_n1.mean():.1f} dBm | csi_mean {out.csi_mean_n1.mean():.1f} | csi_var {out.csi_var_n1.mean():.2f}")
print(f"\n{total} one-second rows -> {os.path.relpath(a.out)}")
