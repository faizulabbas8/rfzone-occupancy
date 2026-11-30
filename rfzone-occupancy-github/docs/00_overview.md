# Overview

Goal: detect room occupancy (EMPTY / PARTIAL / FULL, or your own labels) from Wi-Fi signal strength (RSSI) and
channel state information (CSI) measured by an ESP32, with no camera or wearable.

```
ESP32 --USB serial--> Step 1 collect + label --> data/raw/*.csv
                      Step 2 preprocess       --> data/processed/dataset.csv
                      Step 3 train            --> data/models/model.joblib
                      Step 3b live dashboard  <-- ESP32 serial + model
```

| Step | Folder / script | Input | Output |
|---|---|---|---|
| 1 Collect + label | `step1_data_collection/` (`firmware/serial_csi_node`, `labeler.html`, `collect.py`, `auto_label.py`) | ESP32 | `data/raw/sheet_*.csv`, `raw_*.csv` |
| 2 Preprocess | `step2_data_pipeline/build_dataset.py` | `data/raw/sheet_*.csv` | `data/processed/dataset.csv` |
| 3 Train | `step3_model_training_and_dashboard/train_csv.py` | `dataset.csv` | `data/models/model.joblib`, `metrics.json` |
| 3b Dashboard | `step3_model_training_and_dashboard/live_dashboard/app.py` | model + serial | http://localhost:8000 |

One-time setup: `.venv/bin/python -m pip install -r step3_model_training_and_dashboard/requirements.txt pandas pyserial`
(already done on this PC). Run everything with `.venv/bin/python`.

Run steps 2 and 3 together: `bash run_pipeline.sh`.

The older RF-Zone gateway code (`step3.../rfzone/`, `dashboard/`, `README_rfzone.md`) is kept but is a separate system
(MQTT/UDP, binary packets). The pipeline above does not use it.

## Honest status
* Steps 2, 3 and the dashboard are tested end to end on **synthetic** data only. Real accuracy is unknown until you
  collect real recordings.
* The ESP32 firmware compiles and flashes, and joined a Wi-Fi network briefly, but a stable CSI stream has not been
  achieved yet (see `05_troubleshooting.md`).
