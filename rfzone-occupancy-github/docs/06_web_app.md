# Web app (one site, two pages)

Start (real sensors, auto-detected by USB port path):
```
.venv/bin/python -u step1_data_collection/webapp/server.py
```
It prints the addresses, e.g. `http://<server-IP>:8000/`. Options: `--demo` (simulated sensors), `--http PORT`,
`--host 127.0.0.1` (this PC only), `--ports P1 P2`, `--win 5` (must match build_dataset.py).

| Page | Address | Purpose |
|---|---|---|
| Training | `/training` (also `/`) | 1 record labeled data with both sensors, 2 inspect the training data, 3 build dataset + train + test the model |
| Testing | `/testing` | live prediction from sensor data only: EMPTY / OCCUPIED, rough number of people, confidence, trends |

## Training page
* **Capture plan**: rows of label, good seconds, people (approx. head-count). Start runs the steps in order with a countdown
  (leave/arrange the room), discards warm-up seconds, and marks each second `quality=1/0` (every sensor needs >= min packets and
  RSSI >= min). A step ends after its number of GOOD seconds, so bad seconds lengthen the capture (cap 3x).
* Output: one `data/raw/sheet_multi_<time>.csv` per Start (columns per node, `people`, `quality`, `note`).
* Training data view: samples per label, signal per label, people per label, sessions. Train button runs step 2 + 3.
* Test view: confusion matrix and per-class precision/recall on held-out data, top features.

## Calibration, corrections, capture checks
See [07_calibration_correction_capture_checks.md](07_calibration_correction_capture_checks.md).

## Zones
The Training page has a **Zones** table: what each zone means in number of people (default empty = 0, partially_full = 1-4, full = 5+; edit names and numbers, saved to `data/zones.json`). Quick record fills the label from the head-count using these zones, step 2 (`build_dataset.py`) re-labels every recorded row that has a head-count by its zone (original label kept in `label_raw`; `--no-zones` disables), and the Testing page treats zones whose range is 0 as EMPTY and every other zone as OCCUPIED. After changing zones press **Build dataset + train model** to re-label existing recordings.

## Testing page
No labels are used. The server computes the same 1-second + rolling features as step 2, runs the saved model
(`data/models/model.joblib`, reloaded when it changes) and shows: EMPTY/OCCUPIED (any label other than `empty` / `outside_empty`
counts as occupied, smoothed over 5 s), estimated people, class confidence, probability and people trends, raw RSSI / CSI variance.

## People estimate
`estimate = sum over classes of P(class) x people(class)`, where `people(class)` is the mean `people` value you typed for that label while
recording (or a guess from the label text: `1_person` = 1, `2_3_people` = 2.5). It is only as fine as your classes: record steps
with different head-counts. Treat it as rough.

## Notes
* The server owns the serial ports; close labeler.html / collect.py / any serial monitor. It resets each board when it connects.
* `--host 0.0.0.0` (default) makes the app reachable by other devices on the network, with no password: anyone who can reach the port can
  start/stop recording and run training. Use `--host 127.0.0.1` on shared networks.
* Single-node sheets from `collect.py` and multi-node sheets from the web app have different columns; do not mix them in `data/raw/`.
