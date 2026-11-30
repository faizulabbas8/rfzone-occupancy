# Troubleshooting (what we hit on this PC)

| Symptom | Cause / fix |
|---|---|
| `Could not open /dev/ttyUSB0` | Another program holds the port (Chrome tab with labeler.html, collect.py). Check `fuser -v /dev/ttyUSB0`, close it. |
| Boot loop `No bootable app partitions` | Nothing flashed. Flash the sketch (1.2). |
| Serial shows garbage or nothing | Boot messages are 115200, the sketch prints at 921600. |
| `# connecting....` forever, `status=1` | SSID not visible on 2.4 GHz. `lab-wifi` was never visible from this PC. Check band/SSID/hidden. |
| Joins (event 4) but no IP | Hotspot DHCP did not answer. Firmware now uses a fixed IP (`USE_STATIC_IP`). |
| Joins but stream stops, RSSI -87..-93 dBm at 30 cm | The PC hotspot's radio is far too weak (desktop Intel CNVi Wi-Fi, probably no antenna). Use a phone hotspot or a real router (2.4 GHz, ch 6, 20 MHz). Normal RSSI at 30 cm is about -40 to -50. |
| Almost no frames | No ping replies reach the ESP32: weak link or router blocks ICMP. |
| `ModuleNotFoundError: serial` | Use `.venv/bin/python` (not `python3 -I`). |

Current PC hotspot (temporary test): SSID `rfzone-hotspot`, password `<your-password>`, 2.4 GHz ch 6, PC at 10.42.0.1.
Remove with `nmcli con down rfzone-hotspot` (the PC then rejoins its normal Wi-Fi).
