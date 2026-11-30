#!/usr/bin/env python3
"""STEP 3 - train two random forests on data/processed/dataset.csv  ->  data/models/model.joblib (+ metrics.json)

  python3 step3_model_training_and_dashboard/train_csv.py

 1. RandomForestClassifier  : predicts the ZONE = the `label` column of your sheets (empty, 1_person, 5_people, ...)
 2. RandomForestRegressor   : predicts the NUMBER OF PEOPLE from the `people` column; the prediction is rounded to the
                              nearest whole number (people cannot be a fraction) and never below 0.
Both use the same signal features (RSSI / CSI columns from step 2).

Evaluation: the last recorded session is held out as the test set, provided every label in it also exists in the
training sessions. Otherwise (or with one session) the LAST 25% of every label is held out. Both are optimistic compared with
a recording made on another day, so record more sessions.
"""
import argparse, json, math, os, re, sys
import joblib, numpy as np, pandas as pd
from sklearn.ensemble import ExtraTreesRegressor, RandomForestClassifier, RandomForestRegressor
from sklearn.metrics import balanced_accuracy_score, classification_report, confusion_matrix, mean_absolute_error, r2_score

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "step2_data_pipeline"))
from fusion import FusionClassifier, FusionRegressor, node_columns

_ap = argparse.ArgumentParser()
_ap.add_argument("--data", default=os.path.join(os.path.dirname(__file__), "..", "data"),
                 help="data folder with processed/dataset.csv; models/ is written next to it")
_ap.add_argument("--source", default="own recordings", help="where the training data came from (shown on the Testing page)")
_ap.add_argument("--no-absolute", action="store_true",
                 help="drop absolute signal-level features (RSSI mean, CSI mean) and keep only variability features; "
                      "use when mixing data from different rooms / chips so the model cannot learn 'weak signal = 5 people'")
_ap.add_argument("--fusion", choices=("fused", "plain", "auto"), default="fused",
                 help="with 2+ sensors, for zone and head-count: fused = sensor fusion (default); plain = one model on the plain columns; "
                      "auto = whichever scores better on the held-out data")
_ap.add_argument("--regressor", choices=("extra", "rf", "lgbm", "xgb"), default="xgb",
                 help="head-count model: xgb = XGBoost boosting (default; falls back to lgbm, then rf, if not installed), lgbm = LightGBM boosting ( about 0.1 people lower miss than rf on unseen rooms; falls back to rf if "
                      "LightGBM is not installed), rf = random forest, extra = Extra-Trees")
_args = _ap.parse_args()
root = os.path.abspath(_args.data)
df = pd.read_csv(f"{root}/processed/dataset.csv").reset_index(drop=True)
if df["label"].nunique() < 2:        # never replace a working model with one that can only ever answer one zone
    print(f"NOT TRAINED: the data has only one zone ({df['label'].iloc[0]!r}). A classifier needs at least two.\n"
          "The existing model was left unchanged. Record the other zones, or build the public-data model.")
    raise SystemExit(0)
_mp = f"{root}/processed/meta.json"
NORMALIZED = bool(json.load(open(_mp)).get("normalized")) if os.path.exists(_mp) else False
X_cols = [c for c in df.columns if c.startswith(("rssi_", "csi_"))]
if _args.no_absolute:
    X_cols = [c for c in X_cols if not re.match(r"^(rssi|csi)_mean(_n\d+)?(_avg|_m30)?$", c)]
    print("features (variability only):", ", ".join(X_cols))


def guess(l):
    """head-count a label stands for, when the sheet has no `people` value: empty->0, 1_person->1, 2_3_people->2.5"""
    l = str(l).lower()
    if l in ("empty", "outside_empty"): return 0.0
    n = re.findall(r"\d+", l)
    return (int(n[0]) + int(n[1])) / 2 if len(n) >= 2 else (float(n[0]) if n else None)


def to_people(x):
    """round to the nearest whole number (0.5 rounds up), never negative"""
    return max(0, int(math.floor(float(x) + 0.5)))


# ---- target for the regressor: recorded `people`, else guessed from the label ----
ppl = df["people"] if "people" in df.columns else pd.Series(np.nan, index=df.index)
ppl = ppl.where(ppl.notna(), df["label"].map(guess))
df["people_target"] = pd.to_numeric(ppl, errors="coerce")

# ---- train / test split ----
sessions = df["session"].unique()
te = pd.Series(False, index=df.index)
whole, partial = [], []
for lab, g in df.groupby("label"):
    ss = list(dict.fromkeys(g["session"]))                     # recordings of this zone, in order
    if len(ss) >= 2:                                           # hold out the LAST whole recording of this zone
        te[g.index[g["session"] == ss[-1]]] = True; whole.append(lab)
    else:                                                      # only one recording: hold out its last 25%
        te[g.index[int(len(g) * 0.75):]] = True; partial.append(lab)
note = ("test = last whole recording of: " + (", ".join(whole) or "none") +
        ("; WARNING last 25% of the only recording of: " + ", ".join(partial) + " (optimistic)" if partial else "") +
        f" | {len(sessions)} recordings in total" + ("" if not partial else " - record more sessions"))
tr = ~te

# ---- 1. zone classifier ----
clf = RandomForestClassifier(n_estimators=200, random_state=0, class_weight="balanced")
NODES = node_columns(X_cols)
MULTI = len(NODES) >= 2
fusion = None
if MULTI:                      # sensor fusion: both are scored on the held-out data, --fusion picks the one that is saved
    base_clf = clf
    score = lambda m: float(balanced_accuracy_score(df.loc[te, "label"], m.predict(df.loc[te, X_cols])))
    plain = FusionClassifier(base_clf, fused=False).fit(df.loc[tr, X_cols], df.loc[tr, "label"])
    fused = FusionClassifier(base_clf, fused=True).fit(df.loc[tr, X_cols], df.loc[tr, "label"])
    s_plain, s_fused = score(plain), score(fused)
    clf = fused if _args.fusion == "fused" or (_args.fusion == "auto" and s_fused >= s_plain) else plain
    single = {f"n{k}": float(balanced_accuracy_score(df.loc[te, "label"], fused.per_node_[k].predict(df.loc[te, cs]))) for k, cs in NODES.items()}
    fusion = {"zone_used": "fused" if clf is fused else "plain", "zone_balanced_accuracy": {"fused": s_fused, "plain": s_plain, **single}}
    print("== SENSOR FUSION (zone, balanced accuracy on held-out data) ==")
    print("  " + " | ".join(f"{k} {v*100:.0f}%" for k, v in fusion["zone_balanced_accuracy"].items()) + f"  -> using {fusion['zone_used']}")
else:
    clf.fit(df.loc[tr, X_cols], df.loc[tr, "label"])
zone = clf.predict(df.loc[te, X_cols])
rep = classification_report(df.loc[te, "label"], zone, output_dict=True, zero_division=0)
classes = sorted(set(clf.classes_) | set(df.loc[te, "label"]))
cm = confusion_matrix(df.loc[te, "label"], zone, labels=classes).tolist()
print(note); print("\n== ZONE CLASSIFIER =="); print(classification_report(df.loc[te, "label"], zone, zero_division=0))

# ---- 2. people regressor ----
reg, pmet = None, None
has = df["people_target"].notna()
if has[tr].sum() >= 10 and has[te].sum() >= 1:
    if _args.regressor == "xgb":
        try:
            from xgboost import XGBRegressor
        except ImportError:
            print("XGBoost is not installed (pip install xgboost): using LightGBM instead", flush=True)
            _args.regressor = "lgbm"
    if _args.regressor == "lgbm":
        try:
            from lightgbm import LGBMRegressor
        except ImportError:
            print("LightGBM is not installed (pip install lightgbm): using the random forest instead", flush=True)
            _args.regressor = "rf"
    if _args.regressor == "xgb":
        reg = XGBRegressor(n_estimators=200, max_depth=3, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8, random_state=0, n_jobs=4)
    elif _args.regressor == "lgbm":
        reg = LGBMRegressor(n_estimators=200, learning_rate=0.05, num_leaves=15, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
                            min_child_samples=30, verbose=-1, random_state=0)
    else:
        Reg = ExtraTreesRegressor if _args.regressor == "extra" else RandomForestRegressor
        reg = Reg(n_estimators=300, random_state=0, min_samples_leaf=2, n_jobs=-1)
    if MULTI:
        cand = {n: FusionRegressor(reg, fused=f).fit(df.loc[tr & has, X_cols], df.loc[tr & has, "people_target"]) for n, f in (("fused", True), ("plain", False))}
        mae = {n: float(mean_absolute_error(df.loc[te & has, "people_target"], m.predict(df.loc[te & has, X_cols]))) for n, m in cand.items()}
        best = _args.fusion if _args.fusion != "auto" else "fused" if mae["fused"] <= mae["plain"] else "plain"
        reg = cand[best]; fusion.update(people_used=best, people_mae=mae)
        print(f"== SENSOR FUSION (people, MAE) == fused {mae['fused']:.2f} | plain {mae['plain']:.2f}  -> using {best}")
    else:
        reg.fit(df.loc[tr & has, X_cols], df.loc[tr & has, "people_target"])
    raw = reg.predict(df.loc[te & has, X_cols]); whole = np.array([to_people(v) for v in raw])
    true = df.loc[te & has, "people_target"].to_numpy()
    pmet = {"n_test": int(len(true)), "mae_raw": float(mean_absolute_error(true, raw)),
            "mae_whole": float(mean_absolute_error(true, whole)),
            "exact": float(np.mean(whole == np.rint(true))), "within1": float(np.mean(np.abs(whole - true) <= 1)),
            "r2": float(r2_score(true, raw)) if len(set(true)) > 1 else None,
            "train_people_values": sorted(set(map(float, df.loc[tr & has, "people_target"]))),
            "test_people_values": sorted(set(map(float, true)))}
    print("== PEOPLE REGRESSOR (rounded to whole numbers) ==")
    print(f"MAE {pmet['mae_whole']:.2f} people | exact {pmet['exact']*100:.0f}% | within +-1 {pmet['within1']*100:.0f}% | R2 {pmet['r2']}")
else:
    print("== PEOPLE REGRESSOR == skipped (need at least 10 training rows with a head-count)")

# ---- test cases: a spread of held-out rows, true vs predicted ----
idx = np.flatnonzero(te.to_numpy()); idx = idx[np.linspace(0, len(idx) - 1, min(40, len(idx))).astype(int)] if len(idx) else idx
cases = []
for i in idx:
    row = df.iloc[[i]][X_cols]
    r = {"session": str(df.at[i, "session"])[-26:], "label": str(df.at[i, "label"]), "zone": str(clf.predict(row)[0]),
         "people": None if pd.isna(df.at[i, "people_target"]) else float(df.at[i, "people_target"])}
    if reg is not None:
        v = float(reg.predict(row)[0]); r.update(people_raw=round(v, 2), people_pred=to_people(v))
    cases.append(r)

# ---- final models: refit on ALL rows (the scores above come from the held-out evaluation) ----
clf.fit(df[X_cols], df["label"])
if reg is not None:
    reg.fit(df.loc[has, X_cols], df.loc[has, "people_target"])

# ---- rough head-count per class (used when no regressor is available) ----
people_map = {}
for c in classes:
    v = df.loc[df["label"] == c, "people_target"].mean()
    if v == v: people_map[c] = float(v)

os.makedirs(f"{root}/models", exist_ok=True)
joblib.dump({"model": clf, "regressor": reg, "features": X_cols, "people_map": people_map, "rounding": "nearest",
             "source": _args.source, "normalized": NORMALIZED, "regressor_kind": _args.regressor if reg is not None else None}, f"{root}/models/model.joblib")
json.dump({"source": _args.source, "normalized": NORMALIZED, "note": note, "report": rep, "confusion": {"labels": classes, "matrix": cm}, "people_map": people_map,
           "people": pmet, "test_cases": cases, "train_rows": int(tr.sum()), "test_rows": int(te.sum()),
           "features": {"rssi": [c for c in X_cols if c.startswith("rssi_")], "csi": [c for c in X_cols if c.startswith("csi_")]},
           "importance": sorted(clf.importance() if MULTI else zip(X_cols, map(float, clf.feature_importances_)), key=lambda x: -x[1])[:8],
           "fusion": fusion},
          open(f"{root}/models/metrics.json", "w"), indent=1)
print("\nsaved data/models/model.joblib and metrics.json")
