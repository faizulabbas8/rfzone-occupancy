# RF-Zone – device-free occupancy from Wi-Fi CSI

ESP32 nodes ping a fixed access point; every reply yields CSI (per-subcarrier channel response).
A gateway turns 10-second windows of CSI into **EMPTY / PARTIAL / FULL** plus an **estimated head count**,
and serves a live dashboard.

```
ESP32 nodes --UDP or MQTT--> gateway (rfzone.server) --WebSocket--> dashboard
 (firmware/)           recorder · calibration · engine         (dashboard/index.html)
                              |
                      data/sessions -> rfzone.train -> models/
```

## 1. Try it with no hardware (5 min)
```bash
pip install -r requirements.txt
bash scripts/demo.sh          # simulate data, train, start gateway + simulated nodes
# open http://localhost:8000 and press "Calibrate all rooms" during the first 80 s
pytest -q tests               # 6 end-to-end tests on simulated data
```
The simulator (`rfzone/simulate.py`) is a physical multipath model (static reflections, one scatterer per person,
breathing/fidgeting, walking, shadowing, AGC jitter, noise, packet loss, day-to-day drift).
It validates the plumbing and gives order-of-magnitude behaviour. **It does not predict your lab's accuracy.**

## 2. Hardware setup
* **AP**: one dedicated 2.4 GHz router/AP, fixed channel (1/6/11), 20 MHz, WPA2, fixed position, ~2 m high. Gateway PC on Ethernet.
* **Nodes** (identical ESP32 boards, same antenna type): flash `firmware/csi_node` with ESP-IDF v5.x:
  ```bash
  cd firmware/csi_node && idf.py set-target esp32 && idf.py menuconfig   # "RF-Zone node": node id, SSID, gateway IP, 50 Hz
  idf.py build flash monitor
  ```
  Node ids must match `config/rooms.yaml` (1,2 = lab, 3 = empty space). Wire format: `rfzone/protocol.py`.
  **Firmware status: written to follow Espressif's esp-csi `csi_recv_router` example and its struct layout is unit-checked against
  the Python parser, but it has not been compiled or run on hardware yet.** Expect to fix small build issues for your IDF version/chip.
* **Placement (your 1 + 2 setup)**
  * Lab nodes on *opposite sides* of the desk area (e.g. two far corners), 1.0–1.5 m high, so the AP→node paths cross different desks.
    Keep 30–50 cm from metal cabinets/monitors; never move them during a session.
  * Empty-space node: same AP, same height, own room. It acts as (a) a negative control for false alarms, (b) a presence detector, and
    (c) an environment reference: try `python -m rfzone.train --room lab --nodes 1,2,3` and compare with `--ablate` to see if it helps.
  * Put AP and nodes' coordinates in `config/rooms.yaml` (floor plan only).

## 2b. Firmware and transport options
| | ESP-IDF (`firmware/csi_node`) | Arduino IDE (`firmware/arduino_csi_node`) |
|---|---|---|
| Transport | UDP to the gateway | MQTT to a broker (topic `rfzone/csi/<node id>`) |
| Same packet format | yes (`rfzone/protocol.py`) | yes |
| Status | untested on hardware | untested on hardware (CSI from Arduino is known to work on ESP32-S3) |

The gateway accepts both at the same time: UDP always listens; MQTT turns on when you give it a broker.

**MQTT setup (no admin rights needed)**
```bash
python scripts/broker.py --port 1883            # pure-Python broker on the PC (or install Mosquitto instead)
python -m rfzone.server --mqtt-host 127.0.0.1   # or set gateway.mqtt.host in config/rooms.yaml
```
Arduino IDE: install *esp32 by Espressif* (3.x) in Boards Manager and *PubSubClient* in Library Manager, open
`firmware/arduino_csi_node/arduino_csi_node.ino`, edit the CONFIG block (Wi-Fi name/password, broker IP = the PC's lab-LAN IP,
`NODE_ID` unique per board), pick your board, Upload, and watch the Serial Monitor (115200). Allow TCP 1883 on the PC's lab-LAN interface.
Test the whole MQTT path without hardware: `python -m rfzone.simulate live --mqtt-host 127.0.0.1`.

## 3. Daily workflow
1. **Calibrate every morning (room empty, 3 min)** – dashboard → *Calibrate all rooms*. This is the most important step: noise floor and
   static multipath change from day to day; models are trained on baseline-normalised features, so a same-day empty baseline is what makes
   them transfer. Without it the dashboard warns and falls back to the training-average baseline (measurably worse).
2. **Collect labelled data** – *Data collection* panel: set the true head count, activity, session name → Start/Stop.
   Suggested matrix: counts 0…capacity × {sitting, walking, mixed} × 3–5 min, **several days and seating layouts**.
   Use one session name per day+layout; every session must contain an empty (count 0) segment (the calibration segment counts).
3. **Train**: `python -m rfzone.train --room lab [--ablate] [--algo rf|et|gb|svm|xgb]` – grouped cross-validation by *session*,
   prints presence F1, state F1, count ±1 accuracy, MAE, saves `models/lab.joblib` + confusion matrix. `--ablate` tests every node subset.
4. Dashboard → *Models* shows the saved CV numbers. Press nothing else: the gateway hot-loads models on calibration, or `POST /api/models/reload`.
5. Predictions are logged to `logs/predictions_<date>.csv` (with ground truth when you enter it).

## 4. How it works
* Features per node per 10 s window (`features.py`): static fingerprint, fluctuation level, motion index, band powers
  (0.1–0.5 / 0.5–2 / 2–6 / 6–10 Hz ≈ breathing / fidgeting / gestures / walking), coherence (PCA), RSSI. Amplitude only – ESP32 phase is not usable raw.
* Model (`model.py`): random forest classifier (empty-vs-occupied + count distribution) + random forest regressor (head count).
  Count shown = 0 if P(empty) ≥ 0.5, else rounded regressor output. Smoothed over time (EMA, 2-update hysteresis).
* Rooms with only empty data get a **presence-only** detector (robust z-score of fluctuation features vs the calibration).

## 5. What to expect (honest numbers)
Simulated, 2 lab links, 0–8 people, tested on *unseen sessions* with a same-day baseline:
presence F1 ≈ 1.00, empty-room recognised ≈ 98 %, EMPTY/PARTIAL/FULL F1 ≈ 0.8, head count MAE ≈ 1.1 people (≈ 70 % within ±1).
Exact counts get fuzzy above ~4–5 people; the dashboard therefore shows the probability distribution and a likely range.
Single-link presence detector (empty space): reliably flags 2–3 people / walking, catches a lone walker only part of the time,
and **cannot see one person sitting still**. More links, more days of data and real seating layouts will matter far more than model choice.
Real rooms will differ from the simulator – treat these as upper bounds until you have your own cross-session numbers.

## 6. Layout
`config/rooms.yaml` rooms/nodes · `firmware/csi_node` ESP-IDF node · `rfzone/` protocol, features, dataset, model, train, engine, server, simulate ·
`dashboard/index.html` UI (no external dependencies) · `tests/` · `scripts/demo.sh`.
