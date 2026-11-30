#!/usr/bin/env python3
"""Detect the connected ESP32 chip, then build and upload cluster_csi_node with the right settings.

  python3 flash.py                      one board on USB: found automatically
  python3 flash.py --port /dev/ttyUSB0  (Windows: --port COM3)
  python3 flash.py --all                every ESP board on USB, one after another (chip types may differ)
  python3 flash.py --compile-only --chip esp32c6
  python3 flash.py --prebuilt           upload the ready-made files in prebuilt/ (no Arduino needed; chosen automatically when
                                        arduino-cli is missing). Saved Wi-Fi networks and slave numbers stay on the board.

Needs esptool and pyserial; building also needs arduino-cli with the esp32 core (3.x for C5 / C6).
Stop the web server first: it holds the ports.
Master and slaves get the same firmware.
"""
import argparse, os, re, shutil, subprocess, sys

SKETCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cluster_csi_node")
CHIPS = {  # chip as arduino-cli names it -> minimum esp32 core major version
    "esp32": 2, "esp32s2": 2, "esp32s3": 2, "esp32c3": 2, "esp32c5": 3, "esp32c6": 3}
PREBUILT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prebuilt")
ESPRESSIF_VID = 0x303A                         # the chip's own USB port (no CP210x / CH340 bridge)
USB_VIDS = {0x10C4, 0x1A86, 0x0403, ESPRESSIF_VID}


def run(cmd, **kw):
    return subprocess.run(cmd, text=True, **kw)


def usb_ports():
    from serial.tools import list_ports
    return {p.device: p.vid for p in list_ports.comports() if p.vid in USB_VIDS and not p.device.startswith("/dev/tty.")}


def esptool():
    tool = shutil.which("esptool") or shutil.which("esptool.py")
    return [tool] if tool else [sys.executable, "-m", "esptool"]


def upload_prebuilt(port, chip):
    d = os.path.join(PREBUILT, chip)
    boot = "0x1000" if chip in ("esp32", "esp32s2") else "0x0"
    parts = [(boot, "bootloader.bin"), ("0x8000", "partitions.bin"), ("0xe000", "boot_app0.bin"), ("0x10000", "app.bin")]
    cmd = esptool() + ["--chip", chip, "--port", port, "--baud", "460800", "write_flash", "-z"]
    return run(cmd + [x for off, name in parts for x in (off, os.path.join(d, name))]).returncode


def detect(port):
    """ask the chip's boot loader what it is"""
    r = run(esptool() + ["--port", port, "chip_id"], capture_output=True)
    out = r.stdout + r.stderr
    m = re.search(r"(?:Chip is|Detecting chip type\.*|Chip type:|Connected to)\s*(ESP32(?:-[A-Z]\d+)?)", out)
    if r.returncode or not m:
        raise SystemExit(f"{port}: could not identify the chip. Install esptool (pip install esptool), close other programs using the port, "
                         f"or hold BOOT while it connects.\n{out[-600:]}")
    name = m.group(1).lower()
    s = re.match(r"esp32-([a-z]\d+)", name)
    chip = "esp32" + s.group(1) if s and s.group(1) in ("s2", "s3", "c2", "c3", "c5", "c6", "c61", "h2", "h4", "p4") else "esp32"
    return chip                                 # package names such as ESP32-D0WD are the classic ESP32


def core_major():
    r = run(["arduino-cli", "core", "list"], capture_output=True)
    m = re.search(r"^esp32:esp32\s+(\d+)\.", r.stdout, re.M)
    if not m:
        raise SystemExit("the esp32 core is not installed: arduino-cli core install esp32:esp32")
    return int(m.group(1))


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--port"); ap.add_argument("--all", action="store_true")
ap.add_argument("--chip", choices=sorted(CHIPS), help="skip detection")
ap.add_argument("--native-usb", action="store_true", help="board connected through the chip's own USB port (set automatically on upload)")
ap.add_argument("--compile-only", action="store_true"); ap.add_argument("--prebuilt", action="store_true")
a = ap.parse_args()
prebuilt = a.prebuilt or (not a.compile_only and not shutil.which("arduino-cli"))
if not prebuilt and not shutil.which("arduino-cli"):
    raise SystemExit("arduino-cli not found (install it, or use the Arduino IDE: see docs/08_cluster_setup.md)")
major = 0 if prebuilt else core_major()

if a.compile_only:
    if not a.chip:
        raise SystemExit("--compile-only needs --chip")
    targets = [(None, None)]
else:
    found = usb_ports()
    if a.port:
        targets = [(a.port, found.get(a.port))]
    elif not found:
        raise SystemExit("no ESP board found on USB (data cable? driver?)")
    elif len(found) > 1 and not a.all:
        raise SystemExit("several boards found: " + ", ".join(found) + "\nuse --all, or choose one with --port")
    else:
        targets = list(found.items())

failed = []
for port, vid in targets:
    chip = a.chip or detect(port)
    if chip not in CHIPS:
        print(f"{port or 'compile'}: {chip} is not supported (no Wi-Fi, or not in the Arduino core)"); failed.append(port or chip); continue
    if prebuilt:
        if not os.path.isdir(os.path.join(PREBUILT, chip)) or a.native_usb or (chip != "esp32" and vid == ESPRESSIF_VID):
            print(f"{port}: no ready-made firmware for {chip} on this connection: use arduino-cli (or the board's UART USB port)")
            failed.append(port); continue
        print(f"== {port}: {chip}  (ready-made firmware)")
        if upload_prebuilt(port, chip):
            failed.append(port)
        continue
    if major < CHIPS[chip]:
        print(f"{port or 'compile'}: {chip} needs esp32 core {CHIPS[chip]}.x, installed is {major}.x"); failed.append(port or chip); continue
    fqbn = f"esp32:esp32:{chip}"
    if chip != "esp32" and (a.native_usb or vid == ESPRESSIF_VID):
        fqbn += ":CDCOnBoot=cdc"             # Serial goes to that USB port
    print(f"== {port or 'compile'}: {chip}  ({fqbn})")
    cmd = ["arduino-cli", "compile", "--fqbn", fqbn, SKETCH] + ([] if a.compile_only else ["--upload", "-p", port])
    if run(cmd).returncode:
        failed.append(port or chip)
if failed:
    raise SystemExit("FAILED: " + ", ".join(failed))
print("done")
