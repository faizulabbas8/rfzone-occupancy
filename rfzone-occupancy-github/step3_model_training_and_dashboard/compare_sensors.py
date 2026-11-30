#!/usr/bin/env python3
"""Does fusing several sensors improve accuracy?  Compares, on YOUR recordings, with whole recordings held out:

  * each sensor alone              (features of that sensor only)
  * all sensors fused (features)   (one model sees every sensor's features side by side: what training on your own data does)
  * late fusion                    (one model per sensor, head-counts averaged)

  .venv/bin/python step3_model_training_and_dashboard/compare_sensors.py [--raw data/raw] [--regressor rf|extra]

Method: leave-one-recording-out. Each recording (one sheet = one session) is held out in turn, the models train on the others, and the
held-out seconds are scored. This is stricter than a random split because the model never sees the test recording, even a neighbouring
second of it. Needs recordings with at least two different head-counts; two or more recordings per count make the result meaningful.
Reported: presence accuracy (empty vs people), head-count mean error, exact hits, hits within +-1.
Only your own sheets are used (public-dataset sheets have one receiver and are ignored). Nothing in data/ is changed.
"""
import argparse, glob, os, re, shutil, subprocess, sys, tempfile
import numpy as np, pandas as pd
from sklearn.ensemble import ExtraTreesRegressor, RandomForestRegressor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
ap = argparse.ArgumentParser()
ap.add_argument("--raw", default=os.path.join(ROOT, "data", "raw"), help="folder with sheet_*.csv recordings (default data/raw)")
ap.add_argument("--regressor", choices=("rf", "extra"), default="rf")
ap.add_argument("--no-absolute", action="store_true", help="drop absolute level features (RSSI / CSI mean); keep only variability")
ap.add_argument("--min-seconds", type=int, default=30, help="ignore recordings with fewer good seconds")
a = ap.parse_args()
sys.path.insert(0, os.path.join(ROOT, "step2_data_pipeline"))
from csi_features import is_external

tmp = tempfile.mkdtemp(prefix="cmp_sensors_")
try:
    os.makedirs(os.path.join(tmp, "raw"))
    n_files = 0
    for f in sorted(glob.glob(os.path.join(a.raw, "sheet_*.csv"))):
        if is_external(os.path.basename(f)):
            continue
        try:
            d = pd.read_csv(f)
        except pd.errors.EmptyDataError:
            continue
        if "people" not in d.columns or d["people"].notna().sum() == 0 or int((d.get("quality", 1) == 1).sum()) < a.min_seconds:
            continue
        shutil.copy2(f, os.path.join(tmp, "raw")); n_files += 1
    if not n_files:
        raise SystemExit("No usable recordings (need sheets with a head-count and at least %d good seconds)." % a.min_seconds)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "step2_data_pipeline", "build_dataset.py"), "--data", tmp, "--no-zones"],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("dataset build failed:\n" + r.stdout + r.stderr)
    df = pd.read_csv(os.path.join(tmp, "processed", "dataset.csv"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

df = df[pd.to_numeric(df["people"], errors="coerce").notna()].reset_index(drop=True)
df["people"] = df["people"].astype(float).round().astype(int)
nodes = sorted({int(m.group(1)) for c in df.columns if (m := re.match(r"rssi_mean_n(\d+)$", c))})
feats = [c for c in df.columns if c.startswith(("rssi_", "csi_"))]
if a.no_absolute:
    feats = [c for c in feats if not re.match(r"^(rssi|csi)_mean(_n\d+)?(_avg|_m30)?$", c)]


def cols(ns):
    return [c for c in feats if (m := re.search(r"_n(\d+)", c)) and int(m.group(1)) in ns]


# sessions: keep only rows where every sensor delivered (needed for a fair comparison on identical rows)
need = cols(nodes)
df = df.dropna(subset=need).reset_index(drop=True)
sess = df.groupby("session").agg(people=("people", "first"), rows=("people", "size"))
print(f"\n{len(sess)} recording(s), {len(df)} good seconds, sensors found: {', '.join('n%d' % n for n in nodes)}")
print(sess.groupby("people").agg(recordings=("rows", "size"), seconds=("rows", "sum")).rename_axis("people").to_string())

problems = []
if len(nodes) < 2:
    problems.append("only one sensor appears in the recordings: record with both sensors connected")
if sess["people"].nunique() < 2:
    problems.append("all recordings have the same head-count (%s): record at least two different counts, e.g. empty and 4 people" % sorted(int(v) for v in sess["people"].unique()))
if problems:
    print("\nCannot compare yet:\n  - " + "\n  - ".join(problems))
    raise SystemExit(0)
few = [int(k) for k, v in sess.groupby("people").size().items() if v < 2]
if few:
    print(f"\nNote: head-count(s) {few} have only one recording. Held out, that count is never seen in training, so it can only be guessed "
          "wrong. Record each count at least twice (separate runs) for a trustworthy result.")


def make():
    M = ExtraTreesRegressor if a.regressor == "extra" else RandomForestRegressor
    return M(n_estimators=200, min_samples_leaf=2, random_state=0, n_jobs=-1)


variants = {f"sensor n{n} only": cols([n]) for n in nodes}
variants["all sensors fused"] = cols(nodes)
pred = {k: np.full(len(df), np.nan) for k in variants}
sessions = df["session"].values
for s in sess.index:
    te, tr = sessions == s, sessions != s
    if df.loc[tr, "people"].nunique() < 2:
        continue
    for k, c in variants.items():
        pred[k][te] = make().fit(df.loc[tr, c], df.loc[tr, "people"]).predict(df.loc[te, c])
single = [k for k in variants if k.endswith("only")]
pred["late fusion (average)"] = np.nanmean([pred[k] for k in single], axis=0)

y = df["people"].values
ok = ~np.isnan(pred["all sensors fused"])
print(f"\nResults on held-out recordings ({int(ok.sum())} seconds scored):\n")
print(f"{'':28s}{'presence':>10s}{'miss (people)':>15s}{'exact':>8s}{'within 1':>10s}")
rows = {}
for k, p in pred.items():
    pr = np.rint(np.clip(p[ok], 0, None)); t = y[ok]
    rows[k] = (np.mean((pr > 0) == (t > 0)), np.abs(pr - t).mean(), np.mean(pr == t), np.mean(np.abs(pr - t) <= 1))
    r_ = rows[k]
    print(f"{k:28s}{r_[0]*100:9.0f}%{r_[1]:15.2f}{r_[2]*100:7.0f}%{r_[3]*100:9.0f}%")
best = min(rows, key=lambda k: rows[k][1])
alone = min((rows[k][1] for k in single))
fused = rows["all sensors fused"][1]
print(f"\nLowest miss: {best}.")
if fused < alone - 0.05:
    print(f"Fusing the sensors helps: miss {alone:.2f} -> {fused:.2f} people compared with the best single sensor.")
elif fused > alone + 0.05:
    print(f"Fusing did not help here (miss {fused:.2f} vs {alone:.2f} for the best single sensor): the extra sensor adds noise. "
          "Check its placement and signal strength.")
else:
    print("Fusing made no clear difference compared with the best single sensor (within 0.05 people): the other sensor adds little in this setup.")
print("Caution: with only a few recordings these numbers are rough; treat differences below about 0.15 people as noise.")
