# Step 1 - Data collection and labeling

## 1.1 Hardware
* ESP32 on USB (shows as `/dev/ttyUSB0`; you are in group `dialout`).
* A **2.4 GHz** access point at a fixed position, WPA2 or open, channel 1/6/11, 20 MHz. The ESP32 must stay
  connected to it: CSI is measured on the replies to its pings (20 per second).
* Place ESP32 and access point where they will stay. Moving them changes the signal and invalidates old data.

## 1.2 Firmware
File: `step1_data_collection/firmware/serial_csi_node/serial_csi_node.ino`.
1. Edit `WIFI_SSID`, `WIFI_PASS`, `NODE_ID` (1 for the first board, 2 for the second, ...).
   Fixed IP is `10.42.0.(50+NODE_ID)` (`USE_STATIC_IP`), matching the PC hotspot subnet. For a normal router set
   `USE_STATIC_IP 0` to use DHCP.
2. Build and flash (arduino-cli and the ESP32 core 2.0.17 are installed in `~/.local/bin` and `~/.arduino15`):
   `arduino-cli compile --fqbn esp32:esp32:esp32 --upload -p /dev/ttyUSB0 step1_data_collection/firmware/serial_csi_node`
3. Output at 921600 baud, one line per received frame:
   `D,seq,ms,rssi,noise,channel,a0..a51` (a_k = CSI amplitude of subcarrier k). `#` lines are status messages.
Only one program can hold the serial port at a time (flasher, collect.py, a browser tab, ...).

## 1.3 Recording with labels (choose one)
**A. Browser page** `step1_data_collection/labeler.html` (Chrome/Edge): Connect ESP32, click a label button
(`empty`, `1_person`, `2_3_people`, `full`, `outside_empty`, or add your own), watch the live chart, press
*Download sheet CSV*. Data lives in the tab until downloaded. Move the file into `data/raw/`.

**B. Terminal** `collect.py`, writes straight into `data/raw/`:
```
.venv/bin/python step1_data_collection/collect.py --label empty
.venv/bin/python step1_data_collection/collect.py --auto --calibrate 30   # labels from RSSI+CSI vs an empty baseline
```
Files: `sheet_<time>.csv` (1 row per second: time, label, n_pkts, rssi_mean, rssi_std, csi_mean, csi_var, score)
and `raw_<time>.csv` (every frame). Preprocessing uses the sheet files.

**C. Two or more ESP32 together** `collect_multi.py` (one labeled sheet, one row per second, columns per node):
```
.venv/bin/python step1_data_collection/collect_multi.py --label empty \
  --ports /dev/serial/by-path/pci-0000:00:14.0-usb-0:1:1.0-port0 /dev/serial/by-path/pci-0000:00:14.0-usb-0:8:1.0-port0
```
Both boards report the same USB serial number, so identify them by USB port path (`/dev/serial/by-path/...`), which
stays the same as long as each board stays in its USB socket: first port = node 1, second = node 2. Output:
`data/raw/sheet_multi_<time>.csv` with `n_pkts_n1, rssi_mean_n1, ..., csi_var_n2`. Step 2 handles these columns
automatically (rolling features per node, rows dropped when any node has under 5 packets).
Do not mix single-node and multi-node sheets in one `data/raw/`. The live dashboard supports one node only so far.

## 1.4 Automatic labels from RSSI + CSI (optional)
Record an empty room, then label other recordings against it:
```
.venv/bin/python step1_data_collection/auto_label.py --baseline data/raw/sheet_EMPTY.csv data/raw/sheet_X.csv
```
`score = max(csi_var / baseline_var, |rssi - baseline_rssi| / baseline_rssi_std)`; below 2 = EMPTY, below 5 = PARTIAL,
else FULL (`--t1`, `--t2`). **These thresholds are a guess.** In a synthetic test they mislabeled many PARTIAL seconds
as FULL because the empty baseline variance is tiny. Prefer manual labels (labeler.html) for training and use
auto labels only as a quick first pass. Do not keep both the manual and `_autolabeled` copy of one recording in
`data/raw/` (it would count twice).

## 1.5 Good recording practice
* One label per session; a session of 3-5 minutes per label.
* Repeat each label in several separate sessions, ideally on different days/times. Step 3 tests on a held-out
  session, so you need at least 2 sessions to get an honest score.
* Same ESP32 and access point position for all sessions. Record "outside the lab" data separately with its own label.
* Import to Google Sheets: File > Import > Upload the `sheet_*.csv` (Append to current sheet to combine).
