#!/usr/bin/env python3
"""Convert the public WiCount dataset (ESP32-S3 CSI + RSSI, 0-3 people, meeting room) into this project's sheet format.

  .venv/bin/python step2_data_pipeline/import_wicount.py --zip /path/WiCount.zip [--out data/external/wicount/raw] [--decim 8]

Source: https://huggingface.co/datasets/RS2002/WiCount  (CSI-BERT2 authors; check its licence before reuse).
Each CSV is ~60 s of frames (~80 Hz): columns rssi and data = 104 numbers = 52 subcarriers as (imag, real) pairs.
Per 1-second window (after keeping every --decim-th frame to mimic this project's ~10 Hz capture) it writes the same
columns the web recorder writes for one sensor (csi_features.FIELDS with suffix _n1),
plus label (folder 0 -> empty, 1 -> 1_person, n -> n_people), people, quality=1, note.
The zip is read in memory (nothing is extracted to disk).
"""
import argparse, io, json, os, sys, zipfile
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from csi_features import FIELDS, window_features

ap = argparse.ArgumentParser()
ap.add_argument("--zip", required=True)
ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "external", "wicount", "raw"))
ap.add_argument("--decim", type=int, default=8, help="keep every k-th frame (80 Hz / 8 = ~10 Hz like our sensors)")
ap.add_argument("--min-pkts", type=int, default=5)
a = ap.parse_args()
os.makedirs(a.out, exist_ok=True)
z = zipfile.ZipFile(a.zip)
total = 0
for name in sorted(n for n in z.namelist() if n.endswith(".csv")):
    parts = name.split("/")
    try:
        people = int(parts[-2])
    except ValueError:
        continue
    label = "empty" if people == 0 else ("1_person" if people == 1 else f"{people}_people")
    d = pd.read_csv(io.BytesIO(z.read(name)), skip_blank_lines=True)
    d = d.iloc[::a.decim].reset_index(drop=True)
    ts = pd.to_datetime(d["timestamp"])
    raw = np.array([json.loads(s) for s in d["data"]], dtype=float)
    if raw.shape[1] != 104:
        print("skip (unexpected CSI length)", name, raw.shape); continue
    amp = np.hypot(raw[:, 0::2], raw[:, 1::2])                       # 52 subcarrier amplitudes per frame
    sec = ((ts - ts.iloc[0]).dt.total_seconds()).astype(int).to_numpy()
    rows = []
    for s in np.unique(sec)[1:-1]:                                    # drop first / last (partial) second
        m = sec == s; n = int(m.sum())
        if n < 2:
            continue
        f = window_features(d["rssi"].to_numpy()[m], amp[m])           # the same features the live server computes
        rows.append([ts[m].iloc[0].strftime("%H:%M:%S"), label, f[0], round(f[1], 1)] + [round(x, 3) for x in f[2:]] +
                    [people, int(n >= a.min_pkts), "" if n >= a.min_pkts else "few packets"])
    out = pd.DataFrame(rows, columns=["time", "label"] + [f"{c}_n1" for c in FIELDS] + ["people", "quality", "note"])
    fn = os.path.join(a.out, "sheet_wicount_" + "_".join(parts[-2:]).replace(".csv", "")[:40] + ".csv")
    out.to_csv(fn, index=False); total += len(out)
    print(f"{os.path.basename(fn)}: {people} people, {len(out)} s, rssi {out.rssi_mean_n1.mean():.1f}, csi_var {out.csi_var_n1.mean():.2f}")
print(f"\n{total} one-second rows -> {os.path.relpath(a.out)}")
