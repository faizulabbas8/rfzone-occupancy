# RF-Zone occupancy - CSI data pipeline

ESP32 Wi-Fi RSSI + CSI  ->  labeled dataset  ->  model  ->  live dashboard. Full guide in `docs/`.

```
step1_data_collection/                 firmware, labeler.html, collect.py, auto_label.py
step2_data_pipeline/                   build_dataset.py
step3_model_training_and_dashboard/    train_csv.py, live_dashboard/, plus the older RF-Zone gateway code
data/{raw,processed,models}/           all data in one place
docs/                                  00_overview ... 05_troubleshooting
run_pipeline.sh                        steps 2 + 3 in one command
```
Three boards in different rooms (1 USB master + 2 wireless slaves): `docs/08_cluster_setup.md`.
Start with `docs/00_overview.md`. Quick run: collect sessions (step 1) -> `bash run_pipeline.sh` ->
`.venv/bin/python step3_model_training_and_dashboard/live_dashboard/app.py`.
