# Step 2 - Preprocessing

Command: `.venv/bin/python step2_data_pipeline/build_dataset.py [--win 5]`  (output: `data/processed/dataset.csv`)

What it does, in order:
1. Reads every `data/raw/sheet_*.csv` and tags rows with their source file (`session`).
2. Drops rows labeled `unlabeled`, `CALIBRATING`, `nan` or empty.
3. Drops seconds with fewer than 5 packets (too noisy to summarize).
4. For `rssi_mean`, `csi_mean`, `csi_var`, adds rolling mean (`_avg`) and rolling std (`_std`) over the last
   `--win` seconds, computed inside each session only (no leakage across sessions).
5. Writes `data/processed/dataset.csv` and prints the row count per label.

Model features = every column starting with `rssi_` or `csi_`: `rssi_mean, rssi_std, csi_mean, csi_var` plus the
`_avg/_std` rolling columns.

Meaning of the base columns: `rssi_mean/std` = signal strength mean and spread in that second; `csi_mean` = average
CSI amplitude over 52 subcarriers; `csi_var` = how much each subcarrier changes within the second, averaged
(motion sensitivity, usually the best indicator of people).

`--win` must match the dashboard's `--win` (default 5 in both).
