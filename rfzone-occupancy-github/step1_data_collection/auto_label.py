#!/usr/bin/env python3
"""STEP 1b - create labels automatically from RSSI + CSI (offline).

Takes one recording made in an EMPTY room as the baseline, then labels every second of the other
sheet CSVs as EMPTY / PARTIAL / FULL by how far RSSI and CSI variance move away from that baseline:

    score = max( csi_var / base_csi_var ,  |rssi_mean - base_rssi| / base_rssi_std )
    EMPTY if score < T1,  PARTIAL if score < T2,  else FULL

  python3 step1_data_collection/auto_label.py --baseline data/raw/sheet_EMPTY.csv data/raw/sheet_other.csv
Writes data/raw/<name>_autolabeled.csv next to each input (originals untouched).
Thresholds are starting guesses. If you also label by hand (labeler.html), compare the two.
"""
import argparse, os
import pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument("files", nargs="+")
ap.add_argument("--baseline", required=True, help="sheet CSV recorded in an empty room")
ap.add_argument("--t1", type=float, default=2.0)
ap.add_argument("--t2", type=float, default=5.0)
a = ap.parse_args()

b = pd.read_csv(a.baseline)
b = b[b["n_pkts"] >= 5]
if len(b) < 10:
    raise SystemExit("baseline needs at least ~10 good seconds")
base_rssi, base_sd = b["rssi_mean"].mean(), max(b["rssi_mean"].std(), 0.5)
base_var = max(b["csi_var"].mean(), 1e-3)
print(f"baseline: rssi {base_rssi:.1f} +/- {base_sd:.1f}, csi_var {base_var:.2f}  ({len(b)} s)")

for f in a.files:
    d = pd.read_csv(f)
    score = pd.concat([d["csi_var"] / base_var, (d["rssi_mean"] - base_rssi).abs() / base_sd], axis=1).max(axis=1)
    d["score"] = score.round(2)
    d["label"] = pd.cut(score, [-1, a.t1, a.t2, 1e18], labels=["EMPTY", "PARTIAL", "FULL"]).astype(str)
    out = os.path.splitext(f)[0] + "_autolabeled.csv"
    d.to_csv(out, index=False)
    print(f"{os.path.basename(out)}: {d['label'].value_counts().to_dict()}")
