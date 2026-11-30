#!/usr/bin/env python3
"""Build the starting model from the PUBLIC WiCount dataset, with no recording of your own.

  .venv/bin/python step3_model_training_and_dashboard/build_public_model.py [--force-download]

 1. downloads WiCount.zip (9 MB, https://huggingface.co/datasets/RS2002/WiCount, CSI-BERT2 authors) if missing
 2. step 2 (import_wicount.py + build_dataset.py) -> data/external/wicount/processed/dataset.csv, your zones applied
 3. step 3 (train_csv.py): zone classifier + people regressor
 4. installs the model as the ACTIVE model in data/models/ (an existing model is backed up to data/models_backup_<time>/)

Default: plain signal features, so the Testing page can predict immediately. With --normalize the features are relative to an
empty-room baseline (public data: its own empty recording; live: data/baseline.json from 'Calibrate empty room').
Limits: 0-3 people only, ESP32-S3 boards ~1 m from the transmitter, one receiver, another room. Zones above 3 people
(e.g. 'full' = 8+) cannot be learned from it. Record your own sessions to adapt it to your lab.
Check the dataset's licence before reuse (none is stated on its page).
"""
import argparse, os, shutil, subprocess, sys, time, urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
URL = "https://huggingface.co/datasets/RS2002/WiCount/resolve/main/WiCount.zip"
EXT = os.path.join(ROOT, "data", "external", "wicount")
ap = argparse.ArgumentParser()
ap.add_argument("--force-download", action="store_true")
ap.add_argument("--normalize", action="store_true", help="adapt to your room: features relative to an empty-room baseline (needs Calibrate empty room before the model can predict)")
ap.add_argument("--no-install", action="store_true", help="only build data/external/wicount/models, do not replace the active model")
a = ap.parse_args()


def run(*cmd):
    print("$", " ".join(os.path.relpath(c, ROOT) if os.path.isabs(c) and c.startswith(ROOT) else c for c in cmd), flush=True)
    r = subprocess.run([sys.executable, *cmd], cwd=ROOT, text=True)
    if r.returncode:
        raise SystemExit(f"step failed: {cmd[0]}")


os.makedirs(EXT, exist_ok=True)
zp = os.path.join(EXT, "WiCount.zip")
if a.force_download or not os.path.exists(zp):
    print("downloading WiCount.zip ...", flush=True)
    urllib.request.urlretrieve(URL, zp)
print(f"dataset: {os.path.getsize(zp)/1e6:.1f} MB at {os.path.relpath(zp, ROOT)}")
shutil.rmtree(os.path.join(EXT, "raw"), ignore_errors=True)
run("step2_data_pipeline/import_wicount.py", "--zip", zp, "--out", os.path.join(EXT, "raw"))
zones = os.path.join(ROOT, "data", "zones.json")
run("step2_data_pipeline/build_dataset.py", "--data", EXT, *(["--zones", zones] if os.path.exists(zones) else []), *(["--normalize"] if a.normalize else []))
run("step3_model_training_and_dashboard/train_csv.py", "--data", EXT, "--source", "public WiCount dataset (ESP32-S3, 0-3 people" + (", vs empty-room baseline)" if a.normalize else ")"))

if a.no_install:
    print("\nBuilt data/external/wicount/models (NOT installed as the active model: --no-install)."); raise SystemExit(0)

act = os.path.join(ROOT, "data", "models")
if os.path.exists(os.path.join(act, "model.joblib")):
    bk = os.path.join(ROOT, "data", "models_backup_" + time.strftime("%Y%m%d_%H%M%S"))
    shutil.copytree(act, bk); print("previous model backed up to", os.path.relpath(bk, ROOT))
os.makedirs(act, exist_ok=True)
for f in ("model.joblib", "metrics.json"):
    shutil.copy2(os.path.join(EXT, "models", f), os.path.join(act, f))
print("\nInstalled as the active model: data/models/model.joblib (the Testing page reloads it automatically).")
