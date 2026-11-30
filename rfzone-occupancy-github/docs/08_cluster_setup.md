# Cluster setup: 1 master + 2 slaves in different rooms

```
          Wi-Fi router or phone hotspot (2.4 GHz): every board measures CSI from it
 slave (adapter) --ESP-NOW radio--> master (USB) --> computer running RF-Zone --> web page
 slave (adapter) --ESP-NOW radio--/
```
The slaves send their readings **directly to the master by radio (ESP-NOW)**, so networks that block device-to-device
traffic do not stop detection. All boards must be within radio range of the master and on the same Wi-Fi channel
(automatic with one router or hotspot; with several access points an unlinked slave tries the other channels every 20 s).
Not yet tested on real boards. **Every board needs the same firmware version.**

## Hardware
* 3 ESP32 boards (ESP32, S2, S3 or C3) and a 2.4 GHz router or phone hotspot.
* 2 USB power adapters (5 V, 1 A or more) and USB cables for the slaves; 1 USB **data** cable for the master.
* Only if a board has no usable on-board LED: an LED + 330 ohm resistor on a free pin (set `LED_PIN_OVERRIDE`).
* Placement: each board where its signal at the dashboard is better than about -75 dBm, fixed (not moved after recording).

## Quick setup from the Training page
1. Upload the firmware to every board once (below). `ROUTER_SSID` can stay empty.
2. Plug each board by USB into the computer running RF-Zone: **Sensors > Wi-Fi settings**, choose the network, **Save to boards on USB**.
3. Leave the master on USB, move the slaves to adapters, and wait for **✓ All 2 slaves detected**.
4. On the same page: **1 Calibrate**, **2 Record**, **3 Train**. Everything else is under **More options**.

## Supported chips
| Chip | esp32 core | Status |
|---|---|---|
| ESP32, S2, S3, C3 | 2.0.17 or 3.3.13 | compiles |
| C5, C6 | 3.3.13 | compiles; kept on 2.4 GHz 802.11b/g |
| H2, H4, P4 | - | no Wi-Fi |
| C2, C61, ESP8266 | - | not supported |

None has been tested on hardware with this sketch. Automatic: `python3 step1_data_collection/firmware/flash.py`
(one board) or `--all`; it detects the chip and picks the settings. In the Arduino IDE select the matching board, and set
**USB CDC On Boot: Enabled** when the cable is in the chip's own USB port. For the **master** prefer a board / port with a
USB-serial chip (CP210x, CH340): reset over the native USB port is untested.

## Firmware (once per board, same file for all)
Sketch: `step1_data_collection/firmware/cluster_csi_node/cluster_csi_node.ino`
1. Set `ROUTER_SSID` / `ROUTER_PASS` to your router (empty = networks already saved on the board, then `YOUR-WIFI`).
2. Stop the web server (it holds the serial ports), plug in one board, then:
   `arduino-cli compile --fqbn esp32:esp32:esp32 --upload -p /dev/ttyUSB0 step1_data_collection/firmware/cluster_csi_node`
   (`esp32s2`, `esp32s3`, `esp32c3` instead of the last `esp32` for other chips.)
3. Start the server again: `.venv/bin/python -u step1_data_collection/webapp/server.py`

No per-board settings and no MAC addresses. The board on the server's USB becomes master (node 1). Slaves find it and
get numbers 2, 3 in the order first seen, remembered by the master. **Power slave 2 first, then slave 3**, and label them.
Keep only the master on the server's USB (a board on USB is always a master, so it is not a slave there).

## LED
| LED | Meaning |
|---|---|
| 3 quick flashes | started |
| fast blink (4 Hz) | joining Wi-Fi, or no CSI frames |
| slow even blink (1 Hz) | slave does not hear the master |
| 1 short flash per second | master working |
| 2 short flashes per second | slave working, linked to master |
| steady on / off | no power, crashed, or wrong LED pin |

## Using it from a laptop
Nothing is copied to the laptop. Open `http://<server-IP>:8000/` (training) or `/testing`. Recording, training and the data
all stay on the server. Reserve the server's IP in the router so the address does not change. The page has no password.

## Number of slaves
Testing page, **Slaves to connect** (0-5, saved in `data/cluster.json`). It sets how many rows are listed and counted;
every slave that connects is used regardless. To add one: flash the same sketch, power it, then calibrate and record again.

## Networks that ignore pings (for example campus Wi-Fi)
Each board then hears only the access point's occasional traffic (about 1-10 readings per second). Use a phone hotspot or
your own router for steady readings (20 per second measured on a hotspot).

The server does not auto-reset a master that has no linked slave as long as some frames arrive (30 s without any frame
still resets it).

> The `prebuilt/` firmware is not included in this repository: build it with `flash.py` (needs arduino-cli).

## Flashing without Arduino (for example from a Mac)
Stop RF-Zone (it holds the port; macOS: `launchctl unload ~/Library/LaunchAgents/com.rfzone.plist`), plug in a board:
```
cd ~/rfzone-occupancy
.venv/bin/python -m pip install esptool
.venv/bin/python step1_data_collection/firmware/flash.py --prebuilt
```
Repeat per board, then start RF-Zone again (`launchctl load ...`). Ready-made files cover ESP32, S2, S3, C3 on a UART USB
port. Saved Wi-Fi networks and slave numbers stay on the boards.

## Changing things
* **Reset one board:** Training page, **Reset node N** on its card (not while recording or calibrating).
* **Replaced a slave** (numbers are full or wrong): Training page, **Forget slave numbers**.
* **New network:** plug each board once into the computer running RF-Zone and send the network from the Training page, or set
  `ROUTER_SSID` / `ROUTER_PASS` and re-flash all boards.

## Training with 3 nodes
* Old models and recordings were made with other sensor positions: record again after placing the boards (every zone,
  several sessions).
* Remove the old 2-node recordings from `data/raw/` (Training page "Remove"). Step 2 drops every row that lacks a node
  present in other sheets.
* Use **Build dataset + train model** (own recordings, all nodes). Training that includes the public datasets uses
  **node 1 only**.
* **Sensor fusion** (`step2_data_pipeline/fusion.py`, automatic with 2+ nodes): cross-node mean / max / min features plus one
  model per node, averaged. Zone and head-count both use the fused model (default `--fusion fused`; `plain` or `auto` can
  be chosen). Training prints held-out scores for fused, plain and each single node. If a node goes offline the
  prediction continues from the others, with lower reliability. Retrain once to get a fusion model.
* The model outputs one zone / head-count for everything it was trained on, not a separate result per room.

## If a slave stays at 1 Hz blinking
It does not hear the master. Check: the master is on USB and RF-Zone is running (one short flash per second); all boards
have this firmware version; they are on the same network and channel (serial lines `# connected ... ch N`); and they are
close enough. Wait a minute for the slave to try other channels.
