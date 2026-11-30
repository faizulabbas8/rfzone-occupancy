#!/usr/bin/env python3
"""Train a model from a CHOSEN set of data and install it as the active model.

  .venv/bin/python step3_model_training_and_dashboard/build_combined_model.py [--files a.csv,b.csv] [--no-public] [--normalize] [--no-install]

* public data: --datasets wicount,radiopoints (default wicount). Each is downloaded and converted here on first use.
               wicount = ESP32-S3, 0-3 people; radiopoints = Intel 5300, 0-8 people, 3 rooms. --no-public = none.
* your data  : data/raw/<file> for every name in --files (default: all sheets with a head-count). With public data included they are
               reduced to SENSOR 1 only (the public data has one receiver); without it both sensors are used.
* zones      : data/zones.json is applied (every row relabelled by its head-count)
* --normalize: features relative to the empty room of each source (public: its own empty recordings; yours: data/baseline.json).
Output slot (the model library on the Training page): public + files -> external/combined/models, files only -> external/own/models.
The previous active model is backed up to data/models_backup_<time>/.
"""
import argparse, glob, os, re, shutil, subprocess, sys, time
import pandas as pd

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXT = os.path.join(ROOT, "data", "external", "wicount")
ap = argparse.ArgumentParser()
ap.add_argument("--files", default=None, help="comma-separated sheet names from data/raw (default: all)")
ap.add_argument("--datasets", default=None, help="public datasets to include, comma-separated: wicount, radiopoints (default: wicount)")
ap.add_argument("--no-public", action="store_true", help="include no public dataset (same as --datasets '')")
ap.add_argument("--normalize", action="store_true")
ap.add_argument("--no-zones", action="store_true", help="keep the sheets' own class labels (one class per head-count: empty, 1_person, 2_people ...) instead of your zones")
ap.add_argument("--slot", default=None, help="folder name under data/external for this model (default: combined / own)")
ap.add_argument("--source", default=None, help="text shown as the model's source on the Testing page")
ap.add_argument("--no-install", action="store_true", help="only build the model, keep the active one")
a = ap.parse_args()
DATASETS = [] if a.no_public else [x for x in (a.datasets if a.datasets is not None else "wicount").split(",") if x]
COMB = os.path.join(ROOT, "data", "external", a.slot or ("combined" if DATASETS else "own"))


def run(*cmd):
    print("$", " ".join(os.path.relpath(c, ROOT) if os.path.isabs(c) and c.startswith(ROOT) else c for c in cmd), flush=True)
    if subprocess.run([sys.executable, *cmd], cwd=ROOT, text=True).returncode:
        raise SystemExit(f"step failed: {cmd[0]}")


shutil.rmtree(COMB, ignore_errors=True); os.makedirs(os.path.join(COMB, "raw"))
n_pub = 0
if "radiopoints" in DATASETS:
    RP = os.path.join(ROOT, "data", "external", "radiopoints")
    if not glob.glob(os.path.join(RP, "raw", "sheet_radiopoints_*.csv")):
        run("step2_data_pipeline/import_radiopoints.py", "--download", "--src", os.path.join(RP, "download"), "--out", os.path.join(RP, "raw"))
    for f in glob.glob(os.path.join(RP, "raw", "sheet_radiopoints_*.csv")):
        shutil.copy2(f, os.path.join(COMB, "raw", os.path.basename(f))); n_pub += 1
if "wicount" in DATASETS:
    zp = os.path.join(EXT, "WiCount.zip")
    if not glob.glob(os.path.join(EXT, "raw", "sheet_wicount_*.csv")):
        if not os.path.exists(zp):
            import urllib.request
            os.makedirs(EXT, exist_ok=True); print("downloading WiCount.zip ...", flush=True)
            urllib.request.urlretrieve("https://huggingface.co/datasets/RS2002/WiCount/resolve/main/WiCount.zip", zp)
        run("step2_data_pipeline/import_wicount.py", "--zip", zp, "--out", os.path.join(EXT, "raw"))
    for f in glob.glob(os.path.join(EXT, "raw", "sheet_wicount_*.csv")):
        shutil.copy2(f, os.path.join(COMB, "raw", os.path.basename(f))); n_pub += 1

names = [os.path.basename(x) for x in a.files.split(",") if x] if a.files is not None else \
        [os.path.basename(x) for x in sorted(glob.glob(os.path.join(ROOT, "data", "raw", "sheet_*.csv")))]
n_own = own_rows = 0
for nm in names:
    f = os.path.join(ROOT, "data", "raw", nm)
    if not os.path.isfile(f):
        print("skip (not found):", nm); continue
    try:
        d = pd.read_csv(f)
    except pd.errors.EmptyDataError:
        print("skip (empty file):", nm); continue
    if "people" not in d.columns or d["people"].notna().sum() == 0:
        print("skip (no head-count):", nm); continue
    if DATASETS:
        d = d[[c for c in d.columns if not re.search(r"_n(?!1$)\d+$", c)]]   # public data has one receiver: sensor 1 only
    if int((d["quality"] == 1).sum()) == 0:
        continue
    d.to_csv(os.path.join(COMB, "raw", "sheet_own_" + nm[len("sheet_"):] if nm.startswith("sheet_") else "sheet_own_" + nm), index=False)
    n_own += 1; own_rows += int((d["quality"] == 1).sum())
print(f"training data: {n_pub} public recordings + {n_own} of your sheets ({own_rows} good seconds)")
if not n_pub and not n_own:
    raise SystemExit("nothing selected to train on")

zones = os.path.join(ROOT, "data", "zones.json")
run("step2_data_pipeline/build_dataset.py", "--data", COMB, *(["--no-zones"] if a.no_zones else ["--zones", zones] if os.path.exists(zones) else []), *(["--normalize"] if a.normalize else []))
ds = pd.read_csv(os.path.join(COMB, "processed", "dataset.csv"))
n_own_s = int((~ds["session"].str.startswith(("sheet_wicount_", "sheet_radiopoints_"))).sum())
print(f"training rows: {len(ds) - n_own_s} public + {n_own_s} from your sensors")
NAMES = {"wicount": "WiCount", "radiopoints": "RadioPoints"}
src = ("public " + " + ".join(NAMES[x] for x in DATASETS) + (" + " if n_own_s else "") if DATASETS else "") + (f"{n_own_s} s from your sheets" + (" (sensor 1)" if DATASETS else "") if n_own_s else "") + (", empty-room baseline" if a.normalize else "")
run("step3_model_training_and_dashboard/train_csv.py", "--data", COMB, "--source", a.source or src)
if a.no_install:
    print(f"\nBuilt {os.path.relpath(COMB, ROOT)}/models (NOT installed: --no-install)."); raise SystemExit(0)

act = os.path.join(ROOT, "data", "models")
if os.path.exists(os.path.join(act, "model.joblib")):
    bk = os.path.join(ROOT, "data", "models_backup_" + time.strftime("%Y%m%d_%H%M%S"))
    shutil.copytree(act, bk); print("previous model backed up to", os.path.relpath(bk, ROOT))
os.makedirs(act, exist_ok=True)
for f in ("model.joblib", "metrics.json"):
    shutil.copy2(os.path.join(COMB, "models", f), os.path.join(act, f))
print("\nInstalled as the active model (the Testing page reloads it automatically).")
