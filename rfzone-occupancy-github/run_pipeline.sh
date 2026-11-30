#!/usr/bin/env bash
# Runs step 2 (preprocess) and step 3 (train) on whatever is in data/raw. Step 1 (collection) is interactive.
# usage: bash run_pipeline.sh [--win 5]
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-.venv/bin/python}
echo "== step 2: preprocessing =="; $PY step2_data_pipeline/build_dataset.py "$@"
echo "== step 3: training ==";      $PY step3_model_training_and_dashboard/train_csv.py
echo "== done. dashboard:  $PY step3_model_training_and_dashboard/live_dashboard/app.py =="
