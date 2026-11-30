# Step 3b - Live dashboard

Run with the ESP32 connected and a trained model:
```
.venv/bin/python step3_model_training_and_dashboard/live_dashboard/app.py --port /dev/ttyUSB0
```
Open http://localhost:8000. Try it without hardware: add `--demo` (fake data cycling EMPTY/PARTIAL/FULL every 20 s).

How it works (`live_dashboard/app.py`): a thread reads the serial lines, builds the same 1-second summary as
`labeler.html`, adds the same rolling features as step 2 (verified equal to pandas to ~1e-15), runs the model,
and serves `/api/state` as JSON. `index.html` polls it every second and shows the predicted label, per-class
confidence, RSSI/CSI numbers and a 5-minute trend.

Notes: the serial port is held by the dashboard, so close labeler.html/collect.py first. If the ESP32 is
unplugged the page shows the error and the app retries every 2 s. Without `data/models/model.joblib` it still
shows live readings ("no model yet"). Options: `--win`, `--model`, `--http`, `--baud`.
Only the PC itself can open it (bound to 127.0.0.1).

Not built yet: multiple ESP32 nodes, history stored to disk, alerts.
