#!/usr/bin/env python3
"""RF-Zone web app: capture labeled CSI/RSSI from the connected ESP32 nodes and drive the pipeline.

  .venv/bin/python step1_data_collection/webapp/server.py            # real sensors (auto-detected USB ports)
  .venv/bin/python step1_data_collection/webapp/server.py --demo     # fake 2 nodes, no hardware
Pages: http://localhost:8000/ (Recorder)   http://localhost:8000/pipeline (Dataset, training, live prediction)

The server owns the serial ports (close labeler.html / collect.py / any program using them).
Recording writes ONE csv per Start into data/raw/sheet_multi_<time>.csv, one row per second:
  time,label, [n_pkts,rssi_mean,rssi_std,csi_mean,csi_var]_nK for every node K, quality, note
quality=1 only if every node had >= min_pkts packets and RSSI >= min_rssi that second and the warm-up is over.
A segment finishes after `seconds` GOOD rows, so bad seconds automatically lengthen the capture (cap: 3x).
"""
import argparse, csv, filecmp, glob, json, os, random, re, shutil, statistics as st, subprocess, sys, threading, time
from collections import deque
import pandas as pd, uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "step2_data_pipeline"))
import csi_features as CF          # the same feature code the dataset step and the public-data import use
ap = argparse.ArgumentParser()
ap.add_argument("--ports", nargs="*", help="serial ports, node 1 first (default: auto-detect by USB path)")
ap.add_argument("--baud", type=int, default=921600)
ap.add_argument("--data", default=os.path.join(ROOT, "data"))
ap.add_argument("--http", type=int, default=8000)
ap.add_argument("--host", default="0.0.0.0", help="0.0.0.0 = reachable from other devices by IP; 127.0.0.1 = this PC only")
ap.add_argument("--models", default=None, help="folder with model.joblib / metrics.json (default: <data>/models)")
ap.add_argument("--demo", action="store_true", help="simulate 2 nodes")
ap.add_argument("--wd-after", type=int, default=30, help="watchdog: reset a sensor that delivers (almost) no data for this many seconds; 0 = off")
ap.add_argument("--wd-min-pkts", type=int, default=3, help="watchdog: packets per second below which a sensor counts as silent")
ap.add_argument("--win", type=int, default=5, help="rolling window; must match build_dataset.py")
args = ap.parse_args()

RAW = os.path.join(args.data, "raw")
MODELS = os.path.abspath(args.models) if args.models else os.path.join(args.data, "models")
os.makedirs(RAW, exist_ok=True)
USB_SERIAL_VIDS = {0x10C4, 0x1A86, 0x0403, 0x303A}      # CP210x, CH340, FTDI, Espressif native USB: the chips ESP32 boards use
_pp = {"t": 0.0, "set": set()}


def _usb_serial_ports():
    """Windows / macOS / Linux without /dev/serial: serial ports whose USB chip is a known ESP32 bridge (cached for 1 s)."""
    if time.time() - _pp["t"] > 1.0:
        try:
            from serial.tools import list_ports
            _pp["set"] = {p.device for p in list_ports.comports() if p.vid in USB_SERIAL_VIDS and not p.device.startswith("/dev/tty.")}   # macOS lists every board twice (cu.* and tty.*): use cu.*
        except Exception:
            _pp["set"] = set()
        _pp["t"] = time.time()
    return _pp["set"]


def port_present(p):
    """is this serial port plugged in right now? (wireless slave: has the master relayed data from it recently?)"""
    if p.startswith("relay"):
        return time.time() - relay_seen.get(p, 0) < RELAY_TIMEOUT
    return os.path.exists(p) if p.startswith("/") and "/by-path/" in p else p in _usb_serial_ports()


def detect_ports():
    """ESP32 USB-serial ports present right now. Linux: identified by physical USB port (/dev/serial/by-path), so unplugging and
    replugging the same board in the same port gives the same node number back. Windows / macOS: by port name (COM3, /dev/cu.usbserial-*)."""
    if args.ports:
        return list(args.ports)
    bp = sorted(p for p in glob.glob("/dev/serial/by-path/*-port0") if "usbv2" not in p)
    return bp or sorted(_usb_serial_ports())


ports = ["demo-1", "demo-2"] if args.demo else detect_ports()
N = len(ports)
FIELDS = CF.FIELDS


def new_node(p):
    return {"port": p, "status": "starting", "connected": False, "present": True, "n": 0, "rssi": None, "csi": None, "var": None, "ok": False,
            "role": "", "ip": ""}     # role: "master" once the cluster sketch confirms it


lock = threading.Lock()
scan = {"nets": {}, "state": "idle", "t": 0.0}      # last Wi-Fi scan done by a sensor
WD_GRACE = 45                                # seconds a board gets after a reset to rejoin Wi-Fi before it counts as silent again
WD_MAX = 3                                   # resets within WD_WINDOW before giving up (the cause is physical: cable, power, network)
WD_WINDOW = 600
WD_RETRY = 300                               # after giving up, try again this often
wd = {}                                      # node index -> watchdog state
relay_seen = {}                              # "relay:<mac>" -> time of its last frame relayed by the master
relay_via = {}                               # "relay:<mac>" -> serial port object of that master
RELAY_TIMEOUT = 5                            # seconds without relayed frames before a wireless slave counts as offline
HOST_EVERY = 2                               # how often the board on USB is told "a PC is here" (= you are the master)
HOLD_S = 10                                  # a sensor that drops out for up to this many seconds keeps its last good reading in the live prediction
last_good = {}                               # node index -> (time, features of its last good second)
sers = {}                                    # node index -> open serial port (to send the Wi-Fi setting to the board)
bufs = [[] for _ in range(N)]
node = [new_node(p) for p in ports]
hist = deque(maxlen=180)
cfg = {"min_pkts": 5, "min_rssi": -85, "countdown": 10, "warmup": 3}
R = {"state": "idle", "phase": "", "plan": [], "seg": 0, "cd": 0, "seg_good": 0, "seg_wall": 0, "rows": 0, "good": 0,
     "path": "", "msg": "idle", "nodes": []}
pred = {"label": "no model", "probs": {}, "state": "NO MODEL", "p_occupied": None, "people": None,
        "people_exact": None, "people_range": None}
EMPTY_LABELS = {"empty", "outside_empty"}          # every other label counts as occupied
occ_recent = deque(maxlen=5)                        # smoothing: mean of the last 5 seconds
SMOOTH_PATH = os.path.join(args.data, "smoothing.json")
try:
    SMOOTH = int(json.load(open(SMOOTH_PATH))["seconds"])
except Exception:
    SMOOTH = 5
ppl_recent = deque(maxlen=SMOOTH)                   # head-count smoothing: mean of the last SMOOTH seconds (5 / 15 / 30)


CLUSTER_PATH = os.path.join(args.data, "cluster.json")
MAX_SLAVES = 5                                      # must match MAX_SLAVES in cluster_csi_node.ino
try:
    SLAVES = max(0, min(MAX_SLAVES, int(json.load(open(CLUSTER_PATH))["slaves"])))
except Exception:
    SLAVES = 2                                      # how many wireless slaves the dashboard expects


ZONES_PATH = os.path.join(args.data, "zones.json")
DEFAULT_ZONES = [{"name": "empty", "min": 0, "max": 0}, {"name": "partially_full", "min": 1, "max": 4},
                 {"name": "full", "min": 5, "max": 999}]


def load_zones():
    """Zones = what 'empty' / 'partially full' / 'full' mean in number of people (editable on the Training page)."""
    try:
        z = json.load(open(ZONES_PATH))["zones"]
        if z:
            return z
    except Exception:
        pass
    return DEFAULT_ZONES


def zone_of(n):
    n = int(float(n) + 0.5)
    return next((z["name"] for z in load_zones() if z["min"] <= n <= z["max"]), None)


def empty_labels():
    return EMPTY_LABELS | {z["name"].lower() for z in load_zones() if z["max"] <= 0}


def parse_people(label):
    """Best guess of the head-count a label stands for: empty->0, '1_person'->1, '2_3_people'->2.5, else None."""
    l = str(label).lower()
    if l in EMPTY_LABELS:
        return 0.0
    m = re.findall(r"\d+", l)
    return (int(m[0]) + int(m[1])) / 2 if len(m) >= 2 else (float(m[0]) if m else None)
roll, roll30, bundle, bundle_mtime = {}, {}, None, 0
links = [CF.LinkStats() for _ in range(len(ports))]     # capture health per sensor: bad lines, lost frames (seq gaps), resets
snaps = [deque(maxlen=31) for _ in range(len(ports))]  # (frames, lost, bad) once per second -> last-30-s figures
recent = deque(maxlen=300)                          # last 5 min of per-second rows: used by "correct me" on the Testing page
BASE_PATH = os.path.join(args.data, "baseline.json")
CAL = {"state": "idle", "good": 0, "target": 120, "wall": 0, "msg": "", "nodes": []}
cal_rows = []
base_cache = {"mtime": 0, "data": None}
P = {"running": False, "log": ""}
rfile = {"f": None, "w": None}


# ---------------- sensors ----------------
def reader(k, port):
    import serial
    while True:
        if k >= len(ports) or ports[k] != port:             # slot was cleared (board unplugged for a while): this reader ends
            return
        if not port_present(port):                        # unplugged: stay offline until the board comes back
            node[k].update(connected=False, present=False, n=0, rssi=None, ok=False, status="unplugged: plug the ESP32 back in")
            time.sleep(1); continue
        ser = None
        try:
            ser = serial.Serial(port, args.baud, timeout=1)
            ser.dtr = False; ser.rts = True; time.sleep(0.15); ser.rts = False   # reset the ESP32 so it (re)joins Wi-Fi cleanly
            sers[k] = ser
            node[k].update(connected=True, present=True, status="resetting board…", role="", ip="")
            links[k].new_connection()
            last_host = 0.0
            while True:
                if time.time() - last_host >= HOST_EVERY:     # the cluster firmware makes the board that hears this the master
                    ser.write(b"HOST\n"); last_host = time.time()
                line = ser.readline().decode(errors="ignore").strip()
                if k >= len(ports) or ports[k] != port:
                    ser.close(); return
                if not line and not port_present(port):
                    raise OSError("unplugged")
                if line.startswith("# net\t"):                  # answer to a SCAN request: ssid, channel, rssi, secured
                    f = line.split("\t")
                    if len(f) == 5 and f[1] and f[2].lstrip("-").isdigit() and f[3].lstrip("-").isdigit():
                        old = scan["nets"].get(f[1])
                        if not old or int(f[3]) > old["rssi"]:
                            scan["nets"][f[1]] = {"ssid": f[1], "ch": int(f[2]), "rssi": int(f[3]), "secured": f[4] == "1"}
                    continue
                if line.startswith("# scan done"):
                    scan["state"] = "done"; continue
                if line.startswith("#"):
                    node[k]["status"] = line[:70]
                    if "# role: MASTER" in line:                            # only the cluster sketch says this (may follow the joining dots)
                        node[k]["role"] = "master"
                    if line.startswith("# connected ") and (ip := re.search(r" ip ([0-9.]+)", line)):
                        node[k]["ip"] = ip.group(1)
                    m = re.search(r"'([^']*)'", line)
                    if m and re.search(r"connect|join", line):              # which network this board is on / trying
                        node[k]["ssid"] = m.group(1)
                    continue
                if line.startswith("S,"):                     # master relaying a wireless slave
                    relayed(line, ser)
                    continue
                if not line.startswith("D,"):                 # boot noise / blank line: not a data frame
                    continue
                fr, why = CF.parse_frame(line)                # strict: field count, numbers, ranges, not all zero
                if fr is None:
                    links[k].bad_line(why); continue
                if not links[k].accept(fr):                   # duplicate / out of order
                    continue
                node[k]["status"] = "ok"
                with lock:
                    bufs[k].append((fr["rssi"], fr["amps"]))
        except Exception as e:
            sers.pop(k, None)
            gone = not port_present(port)
            node[k].update(connected=False, present=not gone, n=0 if gone else node[k]["n"],
                           status="unplugged: plug the ESP32 back in" if gone else f"port error: {str(e)[:60]}")
            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            time.sleep(1 if gone else 2)


def relay_slot(port, number):
    """Slot index of a wireless slave (called with `lock` held). The master's node number is used as the dashboard node number
    when that slot is free, so a slave keeps its number whatever order the boards come online in."""
    global N
    if port in ports:
        return ports.index(port)
    want = number - 1
    idle = R["state"] != "running" and CAL["state"] != "running"
    if want < len(ports) and (ports[want].startswith("relay-wait:") or                       # the place kept for it, or one left by
            (idle and not ports[want].startswith("relay") and not port_present(ports[want]))):   # a board unplugged from USB (set-up)
        ports[want] = port; node[want] = new_node(port); links[want] = CF.LinkStats(); snaps[want].clear(); bufs[want].clear()
        wd.pop(want, None); last_good.pop(want, None); sers.pop(want, None)
        return want
    while len(ports) <= want:                                                # keep places for lower numbers not seen yet
        p = port if len(ports) == want else f"relay-wait:{len(ports) + 1}"
        ports.append(p); bufs.append([]); node.append(new_node(p)); links.append(CF.LinkStats()); snaps.append(deque(maxlen=31))
        if p != port:
            node[-1].update(present=False, status="waiting for this wireless node")
    if port not in ports:                                                    # its number is taken by a USB board: append
        ports.append(port); bufs.append([]); node.append(new_node(port)); links.append(CF.LinkStats()); snaps.append(deque(maxlen=31))
    N = len(ports)
    return ports.index(port)


def relayed(line, ser):
    """one "S,<node>,<mac>,<chip>,<seq>,<ms>,<rssi>,<noise>,<channel>,<amps...>" line from the master"""
    f = line.split(",", 4)
    if len(f) != 5 or not f[1].isdigit() or not 2 <= int(f[1]) <= 16 or not re.fullmatch(r"[0-9a-f]{12}", f[2]):
        return
    port = "relay:" + f[2]
    fr, why = CF.parse_frame("D," + f[4])
    with lock:
        if fr is None and port not in ports:
            return
        k = relay_slot(port, int(f[1]))
        relay_seen[port] = time.time(); relay_via[port] = ser
        node[k].update(connected=True, present=True)
        if fr is None:
            links[k].bad_line(why); return
        if not links[k].accept(fr):
            return
        node[k]["status"] = f"ok · wireless {f[3][:10]} via master"
        bufs[k].append((fr["rssi"], fr["amps"]))


def demo_reader(k):
    node[k].update(connected=True, status="demo")
    while True:
        lab = R["plan"][R["seg"]]["label"] if R["state"] == "running" and R["phase"] == "recording" else "empty"
        lvl = {"empty": 0, "outside_empty": 0, "1_person": 1, "2_3_people": 2, "full": 3}.get(lab, 1)
        r = int(-50 - 3 * lvl - k + random.gauss(0, 1.2))
        amps = [20 + random.gauss(0, 0.3 + 0.9 * lvl) for _ in range(52)]
        with lock:
            bufs[k].append((r, amps))
        time.sleep(0.05)


def add_slot(port):
    """a newly plugged-in ESP32: give it the next node number and start reading it"""
    global N
    with lock:
        ports.append(port); bufs.append([]); node.append(new_node(port)); links.append(CF.LinkStats()); snaps.append(deque(maxlen=31))
        N = len(ports); k = N - 1
    threading.Thread(target=lambda: reader(k, port), daemon=True).start()
    return k


FORGET_AFTER = 60       # seconds a sensor must stay unplugged before its slot is cleared


def drop_slot():
    """clear the LAST slot (never a middle one: that would renumber the other sensors and break models / baseline keyed by node number)"""
    global N
    with lock:
        ports.pop(); bufs.pop(); node.pop(); links.pop(); snaps.pop()
        N = len(ports)


def scan_loop():
    """every 2 s: new USB serial port -> new node; vanished port -> node goes offline immediately; a trailing slot that
    stays unplugged for FORGET_AFTER s is cleared (only while no recording / calibration is running)"""
    gone = {}
    while True:
        time.sleep(2)
        try:
            idle = R["state"] != "running" and CAL["state"] != "running"
            while idle and ports and not port_present(ports[-1]):
                t0 = gone.setdefault(ports[-1], time.time())
                if time.time() - t0 < FORGET_AFTER:
                    break
                gone.pop(ports[-1], None); drop_slot()
            for p in [p for p in gone if p in ports and port_present(p)]:
                gone.pop(p)
            for p in detect_ports():
                if p not in ports and port_present(p):
                    add_slot(p)
            for k, p in enumerate(list(ports)):
                if node[k]["connected"] and not port_present(p):
                    node[k].update(connected=False, present=False, n=0, rssi=None, ok=False, status="no data from this wireless node: check its power and Wi-Fi"
                                   if p.startswith("relay") else "unplugged: plug the ESP32 back in")
        except Exception:
            pass


def summ(win):
    return CF.window_features([w[0] for w in win], [w[1] for w in win])


def fmt(v, d=2):
    return "" if v is None else (v if isinstance(v, int) else f"{v:.{d}f}")


# ---------------- model / live prediction ----------------
def load_model():
    global bundle, bundle_mtime
    p = os.path.join(MODELS, "model.joblib")
    if os.path.exists(p) and os.path.getmtime(p) != bundle_mtime:
        import joblib
        bundle, bundle_mtime = joblib.load(p), os.path.getmtime(p)
        roll.clear(); roll30.clear(); occ_recent.clear(); ppl_recent.clear()


def add_zone_view():
    """Zone shown on the Testing page = the CURRENT zones (zones.json) applied to the estimated head-count, so renamed / re-ranged zones
    show immediately. The model's own class names are fixed at training time; probabilities are re-mapped through each class's mean head-count."""
    if pred.get("state") not in ("EMPTY", "OCCUPIED") or pred.get("people_exact") is None or bundle is None:
        pred.update(zone=None, zone_probs={}, zones_stale=False, model_classes=[]); return
    zs = sorted(load_zones(), key=lambda z: z["min"])
    z = zone_of(pred["people_exact"])
    if pred["state"] == "EMPTY":
        z = zone_of(0) or z
    elif z == zone_of(0):                                     # occupied but rounds to 0 people: first non-empty zone
        z = next((x["name"] for x in zs if x["max"] > 0), z)
    pm = bundle.get("people_map") or {}
    zp = {}
    for c, v in pred["probs"].items():
        n = pm.get(c)
        k = (zone_of(n) if n is not None else None) or c
        zp[k] = zp.get(k, 0.0) + v
    classes = [str(c) for c in bundle["model"].classes_]
    pred.update(zone=z, zone_probs={k: round(v, 3) for k, v in zp.items()}, model_classes=classes,
                zones_stale=not all(re.fullmatch(r"empty|\d+_(person|people)", c) for c in classes) and set(classes) != {x["name"] for x in zs})


def load_baseline():
    """empty-room baseline of THESE sensors (data/baseline.json), cached by modification time"""
    if not os.path.exists(BASE_PATH):
        base_cache.update(mtime=0, data=None); return None
    m = os.path.getmtime(BASE_PATH)
    if m != base_cache["mtime"]:
        base_cache.update(mtime=m, data=json.load(open(BASE_PATH)))
    return base_cache["data"]


def people_conf(ex):
    """How much to trust the head-count right now. This measures STABILITY, not proven accuracy: how much the recent predictions
    agree (spread over the smoothing window) and how close the average sits to a whole number. High counts (5+) are capped at
    'medium' because Wi-Fi sensing cannot separate close large counts reliably."""
    h = list(ppl_recent)
    if len(h) < 8:
        return {"level": "warming", "text": "warming up"}
    sd, frac = st.pstdev(h), abs(ex - round(ex))
    lvl = "high" if sd < 0.4 and frac < 0.25 else "medium" if sd < 0.8 and frac < 0.4 else "low"
    if ex >= 4.5 and lvl == "high":
        lvl = "medium"
    return {"level": lvl, "text": {"high": "steady", "medium": "fairly steady", "low": "unsteady, treat as a range"}[lvl],
            "spread": round(sd, 2)}


def predict(feat, ok_nodes):
    """Same features as step2: optional change-versus-empty-room normalisation, then mean/std over the last --win seconds.
    ok_nodes = 1-based numbers of the sensors that delivered a good second. Only the sensors the model was trained on are needed."""
    load_model()
    if bundle is None:
        pred.update(label="no model yet", probs={}, state="NO MODEL", p_occupied=None); return
    need = {int(m.group(1)) for f in bundle["features"] if (m := re.search(r"_n(\d+)", f))}
    missing = sorted(need - set(ok_nodes))
    degraded = bool(missing) and getattr(bundle["model"], "can_degrade", False) and bool(need & set(ok_nodes)) \
        and (bundle.get("regressor") is None or getattr(bundle["regressor"], "can_degrade", False))
    pred["without"] = sorted(missing) if degraded else []
    if degraded:                                       # fusion model: carry on with the sensors that are left
        for key in [k for k in list(roll) + list(roll30) if int(k.rsplit("_n", 1)[1]) in missing]:
            roll.pop(key, None); roll30.pop(key, None)
    elif missing:                                      # a sensor this model needs is unplugged / silent
        roll.clear(); roll30.clear(); occ_recent.clear(); ppl_recent.clear()
        pred.update(label="waiting for sensor " + ", ".join(map(str, missing)), probs={}, state="SENSOR OFFLINE", p_occupied=None,
                    people=None, people_exact=None, people_range=None)
        return
    if bundle.get("normalized"):
        base = load_baseline()
        need = {int(m.group(1)) for f in bundle["features"] if (m := re.search(r"_n(\d+)", f))} - set(pred["without"])
        if base is None or any(f"n{k}" not in base["nodes"] for k in need):
            pred.update(label="needs empty-room calibration", probs={}, state="NEEDS CALIBRATION", p_occupied=None,
                        people=None, people_exact=None, people_range=None)
            return
        feat = CF.normalize_row(feat, base["nodes"])
    row = dict(feat)
    for key in [k for k in feat if k.startswith(CF.ROLL)]:
        d = roll.setdefault(key, deque(maxlen=args.win)); d.append(feat[key])
        row[f"{key}_avg"] = st.mean(d); row[f"{key}_std"] = st.stdev(d) if len(d) > 1 else 0.0
        d2 = roll30.setdefault(key, deque(maxlen=CF.WIN2)); d2.append(feat[key])      # long window, same as build_dataset --win2
        row[f"{key}_m30"] = st.mean(d2); row[f"{key}_s30"] = st.stdev(d2) if len(d2) > 1 else 0.0
    try:
        X = pd.DataFrame([row]).reindex(columns=bundle["features"]) if degraded else pd.DataFrame([row])[bundle["features"]]
        pr = bundle["model"].predict_proba(X)[0]
    except (KeyError, ValueError):
        pred.update(label="model does not match these sensors", probs={}, state="MODEL MISMATCH", p_occupied=None); return
    pred["probs"] = {c: round(float(v), 3) for c, v in zip(bundle["model"].classes_, pr)}
    pred["label"] = max(pred["probs"], key=pred["probs"].get)
    p_occ = 1.0 - sum(v for c, v in pred["probs"].items() if str(c).lower() in empty_labels())
    occ_recent.append(p_occ)
    smooth = st.mean(occ_recent)
    pred["p_occupied"] = round(smooth, 3)
    pred["state"] = "OCCUPIED" if smooth >= 0.5 else "EMPTY"
    reg = bundle.get("regressor")
    if reg is not None:                                # random-forest regressor: head-count, rounded to a whole number
        ppl_recent.append(float(reg.predict(X)[0]))
        ex = st.mean(ppl_recent)
        pred.update(people_exact=round(ex, 2), people=max(0, int(ex + 0.5)), people_src="regressor",
                    people_range=[max(0, int(min(list(ppl_recent)[-5:]) + 0.5)), max(0, int(max(list(ppl_recent)[-5:]) + 0.5))],
                    people_conf=people_conf(ex))
        return
    # no regressor: probability-weighted average of what each class stands for (people_map learned in step 3)
    pred["people_src"] = "classes"
    pm = bundle.get("people_map") or {c: parse_people(c) for c in pred["probs"]}
    mapped = {c: pm[c] for c in pred["probs"] if pm.get(c) is not None}
    tot = sum(pred["probs"][c] for c in mapped)
    if tot > 0:
        ppl_recent.append(sum(pred["probs"][c] * v for c, v in mapped.items()) / tot)
        ex = st.mean(ppl_recent)
        near = [v for c, v in mapped.items() if pred["probs"][c] >= 0.15] or [ex]
        pred.update(people_exact=round(ex, 2), people=0 if pred["state"] == "EMPTY" else max(1, round(ex)),
                    people_range=[round(min(near)), round(max(near))])
    else:
        pred.update(people=None, people_exact=None, people_range=None)


# ---------------- recorder state machine ----------------
def header_row(nodes=None):
    nodes = list(range(N)) if nodes is None else nodes          # slot numbers (0-based); columns are named _n<slot+1>
    return ["time", "label"] + [f"{c}_n{k+1}" for k in nodes for c in FIELDS] + ["people", "quality", "note"]


def sums_cells(sums):
    cells = []
    for s in sums:
        cells += [s[0], fmt(s[1], 1)] + [fmt(v, 3) for v in s[2:]]
    return cells


def write_sheet(path, rows, nodes=None):
    """rows: [(time, label, sums, people, quality, note)] -> a sheet in exactly the recorder's format. sums = one entry per node in `nodes`"""
    with open(path, "w", newline="") as f:
        w = csv.writer(f); w.writerow(header_row(nodes))
        for t, lab, sums, ppl, q, note in rows:
            w.writerow([t, lab] + sums_cells(sums) + [ppl, q, note])


def open_file(nodes):
    path = os.path.join(RAW, f"sheet_multi_{time.strftime('%Y%m%d_%H%M%S')}.csv")
    f = open(path, "w", newline=""); w = csv.writer(f)
    w.writerow(header_row(nodes))
    rfile["f"], rfile["w"] = f, w
    return path


def finish(msg):
    if rfile["f"]:
        rfile["f"].close(); rfile["f"] = rfile["w"] = None
    R.update(state="idle", phase="", msg=msg)


def reset_board(k):
    """hardware reset of one ESP32 through its USB-serial RTS line (same as the dashboard 'Reset sensors' button)"""
    p = ports[k] if k < len(ports) else ""
    if p.startswith("relay:"):                      # wireless slave: ask the master to restart it
        try:
            relay_via[p].write(f"\nRESET\t{p[6:]}\n".encode()); relay_via[p].flush()
            links[k].new_connection()
            return True
        except Exception:
            return False
    ser = sers.get(k)
    if not ser:
        return False
    try:
        ser.dtr = False; ser.rts = True; time.sleep(0.15); ser.rts = False
        links[k].new_connection()
        return True
    except Exception:
        return False


def watchdog(k, now, silent, idle):
    """Reset a sensor that stays silent for --wd-after seconds. Gives up after WD_MAX resets in WD_WINDOW (then it is a cable / power /
    network problem a reset cannot fix), retrying every WD_RETRY seconds and showing 'needs attention' meanwhile."""
    w = wd.setdefault(k, {"since": None, "last": 0.0, "times": [], "total": 0, "state": "ok", "when": ""})
    if not silent:
        w["since"] = None
        if now - w["last"] > WD_GRACE:
            w.update(state="ok", times=[])
        return w
    if w["since"] is None:
        w["since"] = now
    if args.wd_after <= 0 or not idle or now - w["last"] < (WD_RETRY if w["state"] == "attention" else WD_GRACE) or now - w["since"] < args.wd_after:
        return w
    w["times"] = [t for t in w["times"] if now - t < WD_WINDOW]
    if len(w["times"]) >= WD_MAX and w["state"] != "attention":
        w.update(state="attention", last=now)                     # stop resetting; keep the message on screen
        return w
    if reset_board(k):
        w["times"].append(now); w["total"] += 1; w["last"] = now; w["since"] = None
        w["state"] = "attention" if len(w["times"]) >= WD_MAX else "resetting"
        w["when"] = time.strftime("%H:%M:%S")
    return w


def tick():
    with lock:
        wins = [b[:] for b in bufs]
        for b in bufs:
            b.clear()
    NN = min(len(wins), len(node), len(links), len(snaps))   # sensors known right now (grows when an ESP32 is plugged in, shrinks when a slot is cleared)
    sums = [summ(w) for w in wins]
    feat, oks, complete = {}, [], []
    for k, s in enumerate(sums):
        n, rm = s[0], s[1]
        ok = node[k]["connected"] and n >= cfg["min_pkts"] and rm is not None and rm >= cfg["min_rssi"]
        node[k].update(n=n, rssi=None if rm is None else round(rm, 1), csi=None if s[3] is None else round(s[3], 2),
                       var=None if s[4] is None else round(s[4], 2), ok=ok)
        oks.append(ok); complete.append(None not in s)
        if None not in s:
            for fld, v in zip(FIELDS, s):
                feat[f"{fld}_n{k+1}"] = v
    if not args.demo:
        idle_ = R["state"] != "running" and CAL["state"] != "running"
        for k in range(NN):
            if node[k]["connected"]:
                # a cluster master with no slave linked may hear only the access point's broadcasts (about 1 per second): it is not
                # stuck, and a reset would only interrupt the slaves' search. Without any frame at all it is still reset.
                alone = node[k]["role"] == "master" and not any(node[j]["connected"] and ports[j].startswith("relay:") for j in range(NN))
                w = watchdog(k, time.time(), sums[k][0] < (1 if alone else args.wd_min_pkts), idle_)
                node[k]["watchdog"] = {"state": w["state"], "resets": w["total"], "last": w["when"]}
    good = [k for k in range(NN) if oks[k] and complete[k]]                     # sensors with a good second
    act = [k for k in range(NN) if node[k]["connected"]]                        # sensors currently plugged in and open
    allok = bool(act) and all(oks[k] and complete[k] for k in act)
    for k in range(NN):                                # capture health, last-30-s figures
        sm = links[k].summary(); snaps[k].append((sm["frames"], sm["lost"], sm["bad"]))
        a_, b_ = snaps[k][0], snaps[k][-1]
        fr_, lo_ = b_[0] - a_[0], b_[1] - a_[1]
        sm["loss30"] = round(100.0 * lo_ / (fr_ + lo_), 1) if fr_ + lo_ else 0.0
        sm["bad30"] = b_[2] - a_[2]
        node[k]["link"] = sm
    now_ = time.time()
    for k in good:
        last_good[k] = (now_, {key: v for key, v in feat.items() if int(key.rsplit("_n", 1)[1]) - 1 == k})
    held = [k for k in range(NN) if k not in good and node[k]["connected"] and k in last_good and now_ - last_good[k][0] <= HOLD_S]
    for k in range(NN):
        node[k]["held"] = k in held
    feat_pred = {key: v for key, v in feat.items() if int(key.rsplit("_n", 1)[1]) - 1 in good}
    for k in held:                                     # short gap: reuse the last good second so the live view does not flicker to OFFLINE
        feat_pred.update(last_good[k][1])
    predict(feat_pred, {k + 1 for k in good + held})
    pred["held"] = bool(held)
    pc = pred.get("people_conf")
    if pred.get("without") and pc and pc["level"] == "high":      # fewer sensors than the model was trained with
        pc.update(level="medium", text="fairly steady (sensor missing)")
    if held and pc and pc["level"] == "high":          # a reused second is not fresh evidence
        pc.update(level="medium", text="fairly steady (sensor gap)")
    add_zone_view()
    hist.append({"t": time.strftime("%H:%M:%S"), "rssi": [x["rssi"] for x in node[:NN]], "var": [x["var"] for x in node[:NN]],
                 "occ": pred["p_occupied"], "state": pred["state"], "people": pred["people_exact"]})
    recent.append({"time": time.strftime("%H:%M:%S"), "nodes": act, "sums": [sums[k] for k in act], "ok": allok,
                   "ppl": pred.get("people"), "lab": pred.get("label")})

    if CAL["state"] == "running":                      # empty-room calibration: keep good seconds, then write baseline + sheet
        CAL["wall"] += 1
        cn = CAL["nodes"]
        if CAL["wall"] > cfg["warmup"] and all(k < NN and oks[k] and complete[k] for k in cn):
            cal_rows.append((time.strftime("%H:%M:%S"), [sums[k] for k in cn])); CAL["good"] += 1
        CAL["msg"] = f"calibrating, the room must be EMPTY: {CAL['good']}/{CAL['target']} good seconds"
        if CAL["good"] >= CAL["target"]:
            finish_calibration()
        elif CAL["wall"] > 3 * CAL["target"] + cfg["warmup"]:
            CAL.update(state="idle", msg="calibration failed: too many poor seconds, check the sensors")

    if R["state"] != "running":
        return
    if R["phase"] == "countdown":
        R["cd"] -= 1
        lab = R["plan"][R["seg"]]["label"]
        R["msg"] = f"get ready - '{lab}' starts in {max(R['cd'], 0)} s (leave / arrange the room now)"
        if R["cd"] <= 0:
            R.update(phase="recording", seg_good=0, seg_wall=0)
        return
    seg = R["plan"][R["seg"]]
    R["seg_wall"] += 1
    warm = R["seg_wall"] <= seg.get("warmup", cfg["warmup"])
    rn = R["nodes"]                                    # the sensors this recording was started with (fixed columns)
    rok = all(k < NN and oks[k] and complete[k] for k in rn)
    q = int(rok and not warm)
    note = "warmup" if warm else ("" if q else "bad: " + ",".join(f"n{k+1}" for k in rn if not (k < NN and oks[k] and complete[k])))
    row = [time.strftime("%H:%M:%S"), seg["label"]] + sums_cells([sums[k] if k < NN else [0] + [None] * (len(FIELDS) - 1) for k in rn])
    row += ["" if seg["people"] is None else seg["people"], q, note]
    rfile["w"].writerow(row); rfile["f"].flush()
    R["rows"] += 1; R["good"] += q; R["seg_good"] += q
    R["msg"] = f"recording '{seg['label']}': {R['seg_good']}/{seg['seconds']} good seconds" + (" (warm-up)" if warm else "")
    if R["seg_good"] >= seg["seconds"] or R["seg_wall"] >= 3 * seg["seconds"] + cfg["warmup"]:
        R["seg"] += 1
        if R["seg"] >= len(R["plan"]):
            finish(f"done - {R['good']} good rows saved to {os.path.relpath(R['path'], ROOT)}")
        else:
            R.update(phase="countdown", cd=cfg["countdown"], seg_good=0, seg_wall=0)


def finish_calibration():
    """median of every feature over the calibration seconds = what THIS room looks like when empty"""
    cn = CAL["nodes"]; nodes = {}
    for j, k in enumerate(cn):
        nodes[f"n{k+1}"] = {f: float(st.median([r[1][j][FIELDS.index(f)] for r in cal_rows])) for f in CF.BASE_FIELDS}
    json.dump({"created": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": len(cal_rows), "nodes": nodes}, open(BASE_PATH, "w"), indent=1)
    lab = zone_of(0) or "empty"
    path = os.path.join(RAW, f"sheet_multi_cal_{time.strftime('%Y%m%d_%H%M%S')}.csv")
    write_sheet(path, [(t, lab, sums, 0, 1, "empty-room calibration") for t, sums in cal_rows], cn)   # also useful 'empty' training data
    CAL.update(state="idle", msg=f"baseline saved ({len(cal_rows)} s) and {os.path.relpath(path, ROOT)} written")


def tick_loop():
    nxt = time.time()
    while True:
        nxt += 1
        time.sleep(max(0, nxt - time.time()))
        try:
            tick()
        except Exception as e:
            R["msg"] = f"internal error: {e}"


# ---------------- API ----------------
class Seg(BaseModel):
    label: str
    seconds: int
    people: float | None = None      # approx. number of people during this step (blank = guess from the label)


class StartReq(BaseModel):
    plan: list[Seg]
    countdown: int = 10
    warmup: int = 3
    min_pkts: int = 5
    min_rssi: int = -85


app = FastAPI()


@app.middleware("http")
async def always_check(request, call_next):
    """pages and scripts are re-checked on every load, so a browser never mixes old and new files after an update"""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
@app.get("/training")
def page_rec(): return FileResponse(os.path.join(HERE, "recorder.html"))
@app.get("/testing")
@app.get("/dashboard")
def page_dash(): return FileResponse(os.path.join(HERE, "dashboard.html"))
@app.get("/common.js")
def js(): return FileResponse(os.path.join(HERE, "common.js"), media_type="text/javascript")


@app.get("/api/dataset")
def dataset():
    """Per-label summary of data/processed/dataset.csv for the 'training data' view."""
    p = os.path.join(args.data, "processed", "dataset.csv")
    if not os.path.exists(p):
        return {"labels": [], "cols": [], "rows": 0, "sessions": 0}
    d = pd.read_csv(p)
    cols = [c for c in d.columns if c.startswith(("rssi_mean_n", "csi_var_n")) and not c.endswith(("_avg", "_std"))] or \
           [c for c in ("rssi_mean", "csi_var") if c in d.columns]
    rc = lambda c: "raw_" + c if "raw_" + c in d.columns else c      # show real dBm / amplitude, not the normalised values
    labs = []
    for lab, g in d.groupby("label", sort=False):
        ppl = float(g["people"].mean()) if "people" in g and g["people"].notna().any() else parse_people(lab)
        labs.append({"label": lab, "n": len(g), "people": ppl,
                     "stats": {c: {"mean": float(g[rc(c)].mean()), "std": float(g[rc(c)].std(ddof=0))} for c in cols}})
    return {"labels": labs, "cols": cols, "rows": len(d), "sessions": int(d["session"].nunique())}
@app.get("/common.css")
def css(): return FileResponse(os.path.join(HERE, "common.css"), media_type="text/css")


@app.get("/api/state")
def state():
    b = load_baseline()
    return {"nodes": node, "rec": R, "cfg": cfg, "pred": pred, "hist": list(hist), "demo": args.demo,
            "n": N, "slaves": SLAVES, "model": bundle is not None, "model_source": (bundle or {}).get("source"),
            "model_normalized": bool((bundle or {}).get("normalized")), "model_regressor": (bundle or {}).get("regressor_kind"), "cal": CAL, "smoothing": SMOOTH, "wifi": wifi_summary(),
            "baseline": {"created": b["created"], "seconds": b["seconds"]} if b else None}


def wifi_summary():
    """Is the sensor Wi-Fi up? connected = at least one sensor is receiving frames from its network."""
    live = [n for n in node if n["connected"]]
    flowing = [n for n in live if n.get("ok") or n.get("n", 0) > 0]
    ssid = next((n.get("ssid") for n in (flowing or live) if n.get("ssid")), None)
    if not live:
        st, msg = "none", "No sensor plugged in"
    elif flowing:
        st, msg = "connected", f"Connected to {ssid or 'Wi-Fi'}: {len(flowing)} of {len(node)} sensor(s) streaming"
    elif any(re.search(r"cannot join|disconnected", n.get("status", "")) for n in live):
        st, msg = "failed", f"Cannot join {ssid or 'the network'}: check the name and password, 2.4 GHz only, and the signal"
    else:
        st, msg = "joining", f"Joining {ssid or 'Wi-Fi'}…"
    return {"state": st, "ssid": ssid, "streaming": len(flowing), "sensors": len(node), "msg": msg}


class ResetReq(BaseModel):
    mode: str = "sensors"            # "sensors" = reboot the boards and clear the live history; "system" = restart this whole program


@app.post("/api/reset")
def reset(r: ResetReq):
    """Dashboard 'Reset' button. Refused while a recording or calibration is running (it would corrupt the sheet)."""
    if R["state"] == "running" or CAL["state"] == "running":
        return {"ok": False, "error": "a recording or calibration is running: stop it first"}
    if r.mode == "system":
        def again():
            time.sleep(0.6)
            os.execv(sys.executable, [sys.executable] + sys.argv)         # same program, same options, fresh start (ports and web server reopen)
        threading.Thread(target=again, daemon=True).start()
        return {"ok": True, "mode": "system"}
    n = 0
    slaves = [k for k, p in enumerate(list(ports)) if p.startswith("relay:") and node[k]["connected"]]
    for k in slaves:                                   # slaves first: the message has to pass through the master
        n += reset_board(k)
    if slaves:
        time.sleep(0.5)
    for k, ser in list(sers.items()):
        n += reset_board(k)
    with lock:
        for b in bufs:
            b.clear()
    ppl_recent.clear(); hist.clear(); recent.clear()
    return {"ok": True, "mode": "sensors", "sensors": n}


@app.post("/api/node/{number}/reset")
def reset_node(number: int):
    """Reset one sensor: a USB board through its serial line, a wireless slave through the master."""
    if R["state"] == "running" or CAL["state"] == "running":
        return {"ok": False, "error": "a recording or calibration is running: stop it first"}
    k = number - 1
    if not 0 <= k < len(ports):
        return {"ok": False, "error": "there is no such node"}
    wireless = ports[k].startswith("relay")
    if wireless and not node[k]["connected"]:
        return {"ok": False, "error": f"node {number} is offline, so a reset cannot reach it: unplug its power adapter and plug it in again"}
    if not reset_board(k):
        return {"ok": False, "error": f"node {number} could not be reset: check its connection"}
    with lock:
        if k < len(bufs):
            bufs[k].clear()
    last_good.pop(k, None)
    return {"ok": True, "msg": f"reset sent to node {number}; it is back in about 10 to 30 seconds"}


class SlavesReq(BaseModel):
    slaves: int


@app.post("/api/cluster/slaves")
def set_slaves(r: SlavesReq):
    """How many slaves the dashboard should expect and list. Display only: any slave that connects is used."""
    global SLAVES
    if not 0 <= r.slaves <= MAX_SLAVES:
        return {"ok": False, "error": f"choose 0 to {MAX_SLAVES} slaves"}
    SLAVES = r.slaves
    json.dump({"slaves": SLAVES}, open(CLUSTER_PATH, "w"))
    return {"ok": True, "slaves": SLAVES}


@app.post("/api/cluster/forget")
def cluster_forget():
    """The master forgets which board has which node number (use after replacing a slave). Slaves are numbered again as they appear."""
    if R["state"] == "running" or CAL["state"] == "running":
        return {"ok": False, "error": "a recording or calibration is running: stop it first"}
    sent = 0
    for k, ser in list(sers.items()):
        try:
            ser.write(b"\nNODESCLEAR\n"); ser.flush(); sent += 1
        except Exception:
            pass
    if not sent:
        return {"ok": False, "error": "no sensor is connected on USB: plug in the master"}
    time.sleep(0.5)                       # let frames that still carry the old numbers arrive first
    with lock:                            # free the wireless places so that every slave takes the number the master gives it now
        for k, p in enumerate(ports):
            if p.startswith("relay:"):
                relay_seen.pop(p, None); relay_via.pop(p, None); wd.pop(k, None); last_good.pop(k, None)
                ports[k] = f"relay-wait:{k + 1}"; node[k] = new_node(ports[k]); links[k] = CF.LinkStats(); snaps[k].clear(); bufs[k].clear()
                node[k].update(present=False, status="waiting for this wireless node")
    return {"ok": True, "sent": sent}


@app.post("/api/wifi/default")
def wifi_default():
    """Back to the built-in network (YOUR-WIFI, no credentials): every sensor forgets its remembered networks and restarts."""
    sent = 0
    for k, ser in list(sers.items()):
        try:
            ser.write(b"\nWIFICLEAR\n"); ser.flush(); sent += 1
        except Exception:
            pass
    return {"ok": True, "sent": sent} if sent else {"ok": False, "error": "no sensor is connected: plug in an ESP32 first"}


@app.post("/api/wifi/scan")
def wifi_scan():
    """Ask one connected sensor which 2.4 GHz networks it can hear (a few seconds). Result: GET /api/wifi/scan."""
    ks = [k for k in sers if node[k]["connected"]]
    if not ks:
        return {"ok": False, "error": "no sensor is connected: plug in an ESP32 first"}
    scan.update(nets={}, state="scanning", t=time.time())
    try:
        sers[ks[0]].write(b"\nSCAN\n"); sers[ks[0]].flush()
    except Exception as e:
        scan["state"] = "idle"; return {"ok": False, "error": f"could not talk to the sensor: {e}"}
    return {"ok": True}


@app.get("/api/wifi/scan")
def wifi_scan_result():
    if scan["state"] == "scanning" and time.time() - scan["t"] > 20:
        scan["state"] = "done"
    return {"state": scan["state"], "nets": sorted(scan["nets"].values(), key=lambda n: -n["rssi"])}


class WifiReq(BaseModel):
    ssid: str
    password: str = ""


@app.post("/api/wifi")
def set_wifi(r: WifiReq):
    """Send the 2.4 GHz Wi-Fi name + password to every connected sensor. The board stores it in flash and restarts, so the same
    sensors work in any place (phone hotspot, router, ...) without re-flashing."""
    ssid, pw = r.ssid.strip(), r.password
    if not ssid or any(c in ssid + pw for c in "\t\r\n") or len(ssid) > 32 or len(pw) > 63:
        return {"ok": False, "error": "SSID 1-32 characters, password up to 63, no tabs or line breaks"}
    sent = 0
    for k, ser in list(sers.items()):
        try:
            ser.write(f"\nWIFI\t{ssid}\t{pw}\n".encode()); ser.flush(); sent += 1
        except Exception:
            pass
    if not sent:
        return {"ok": False, "error": "no sensor is connected: plug in the ESP32 first"}
    return {"ok": True, "sent": sent}


class SmoothReq(BaseModel):
    seconds: int


@app.post("/api/smoothing")
def set_smoothing(r: SmoothReq):
    """Head-count smoothing window of the Testing page: 5, 15, 30 or 60 s (longer = steadier, slower to react)."""
    global ppl_recent, SMOOTH
    if r.seconds not in (5, 15, 30, 60):
        return {"ok": False, "error": "seconds must be 5, 15, 30 or 60"}
    SMOOTH = r.seconds
    ppl_recent = deque(list(ppl_recent)[-SMOOTH:], maxlen=SMOOTH)
    json.dump({"seconds": SMOOTH}, open(SMOOTH_PATH, "w"))
    return {"ok": True, "seconds": SMOOTH}


class CalReq(BaseModel):
    seconds: int = 120


@app.post("/api/calibrate")
def calibrate(r: CalReq):
    """Empty-room calibration: the room must be empty. Writes data/baseline.json and an 'empty' sheet."""
    if R["state"] == "running" or CAL["state"] == "running":
        return {"ok": False, "error": "a recording or calibration is already running"}
    act = [k for k in range(len(node)) if node[k]["connected"]]
    if not act:
        return {"ok": False, "error": "no sensor is connected: plug in an ESP32 (it is detected automatically)"}
    cal_rows.clear()
    CAL.update(state="running", good=0, target=max(30, min(r.seconds, 900)), wall=0, msg="calibrating, the room must be EMPTY", nodes=act)
    return {"ok": True}


@app.post("/api/calibrate/cancel")
def calibrate_cancel():
    CAL.update(state="idle", msg="calibration cancelled, nothing saved"); cal_rows.clear()
    return {"ok": True}


class CorrectReq(BaseModel):
    people: int
    seconds: int = 30


@app.post("/api/correct")
def correct(r: CorrectReq):
    """'Correct me': the last N good seconds get the TRUE head-count the user typed and are saved as labeled data."""
    if r.people < 0 or r.people > 999:
        return {"ok": False, "error": "people must be between 0 and 999"}
    rows = [x for x in list(recent)[-max(5, min(r.seconds, 120)):] if x["ok"] and x["nodes"]]
    if rows:
        rows = [x for x in rows if x["nodes"] == rows[-1]["nodes"]]            # same set of sensors throughout
    if len(rows) < 5:
        return {"ok": False, "error": "fewer than 5 good seconds in the last window; check that all sensors are streaming"}
    lab = zone_of(r.people) or f"{r.people}_people"
    path = os.path.join(RAW, f"sheet_multi_corr_{time.strftime('%Y%m%d_%H%M%S')}.csv")
    write_sheet(path, [(x["time"], lab, x["sums"], r.people, 1, f"corrected on Testing page; model said {x['ppl']} ({x['lab']})") for x in rows], rows[-1]["nodes"])
    return {"ok": True, "seconds": len(rows), "label": lab, "file": os.path.relpath(path, ROOT)}


@app.get("/api/corrections")
def corrections():
    out = {}
    for f in glob.glob(os.path.join(RAW, "sheet_multi_corr_*.csv")):
        try:
            d = pd.read_csv(f)
        except Exception:
            continue
        for p, n in d["people"].value_counts().items():
            out[int(p)] = out.get(int(p), 0) + int(n)
    return {"by_people": dict(sorted(out.items())), "files": len(glob.glob(os.path.join(RAW, "sheet_multi_corr_*.csv")))}


@app.post("/api/start")
def start(r: StartReq):
    if R["state"] == "running":
        return {"ok": False, "error": "already recording"}
    act = [k for k in range(len(node)) if node[k]["connected"]]
    if not act:
        return {"ok": False, "error": "no sensor is connected: plug in an ESP32 (it is detected automatically)"}
    plan = []
    for s in r.plan:
        lab = s.label.strip().replace(",", "_").replace(" ", "_")
        if lab:
            plan.append({"label": lab, "seconds": max(5, s.seconds),
                         "people": s.people if s.people is not None else parse_people(lab)})
    if not plan:
        return {"ok": False, "error": "empty plan"}
    cfg.update(min_pkts=r.min_pkts, min_rssi=r.min_rssi, countdown=max(0, r.countdown), warmup=max(0, r.warmup))
    path = open_file(act)
    R.update(state="running", phase="countdown", plan=plan, seg=0, cd=cfg["countdown"], seg_good=0, seg_wall=0,
             rows=0, good=0, path=path, msg="starting", nodes=act)
    return {"ok": True, "path": os.path.relpath(path, ROOT)}


class ZoneIn(BaseModel):
    name: str
    min: int
    max: int


class ZonesReq(BaseModel):
    zones: list[ZoneIn]


@app.get("/api/zones")
def get_zones(): return {"zones": load_zones()}


@app.post("/api/zones")
def set_zones(r: ZonesReq):
    zs = []
    for z in r.zones:
        name = re.sub(r"[^A-Za-z0-9_]+", "_", z.name.strip()).strip("_")
        if not name:
            return {"ok": False, "error": "every zone needs a name"}
        if z.min < 0 or z.min > z.max:
            return {"ok": False, "error": f"zone '{name}': 'from' must be 0 or more and not above 'to'"}
        zs.append({"name": name, "min": z.min, "max": z.max})
    if not zs:
        return {"ok": False, "error": "define at least one zone"}
    if len({z["name"] for z in zs}) != len(zs):
        return {"ok": False, "error": "zone names must be different"}
    zs.sort(key=lambda z: z["min"])
    for a_, b_ in zip(zs, zs[1:]):
        if b_["min"] <= a_["max"]:
            return {"ok": False, "error": f"zones '{a_['name']}' and '{b_['name']}' overlap"}
    json.dump({"zones": zs}, open(ZONES_PATH, "w"), indent=1)
    return {"ok": True, "zones": zs}


class SwitchReq(BaseModel):
    label: str
    seconds: int = 300
    people: float | None = None
    countdown: int = 3
    immediate: bool = False      # while recording: apply from the very next second (no countdown, no warm-up)


@app.post("/api/switch")
def switch(r: SwitchReq):
    """Change label / head-count: while recording, ends the current step and continues in the SAME file with the new one."""
    lab = r.label.strip().replace(",", "_").replace(" ", "_")
    if not lab:
        return {"ok": False, "error": "label is empty"}
    people = r.people if r.people is not None else parse_people(lab)
    seg = {"label": lab, "seconds": max(5, r.seconds), "people": people}
    if R["state"] != "running":
        return start(StartReq(plan=[Seg(label=lab, seconds=seg["seconds"], people=people)], countdown=r.countdown,
                              warmup=cfg["warmup"], min_pkts=cfg["min_pkts"], min_rssi=cfg["min_rssi"]))
    if r.immediate:
        seg["warmup"] = 0
    R["plan"] = R["plan"][:R["seg"] + 1] + [seg]
    R.update(seg=R["seg"] + 1, phase="recording" if r.immediate else "countdown", cd=max(0, r.countdown), seg_good=0, seg_wall=0)
    return {"ok": True}


@app.post("/api/stop")
def stop():
    if R["state"] == "running":
        finish(f"stopped - {R['good']} good rows saved to {os.path.relpath(R['path'], ROOT)}")
    return {"ok": True}


@app.get("/api/files")
def files():
    out = []
    for p in sorted(glob.glob(os.path.join(RAW, "sheet_*.csv")), reverse=True):
        try:
            d = pd.read_csv(p)
            good = int((d["quality"] == 1).sum()) if "quality" in d else len(d)
            labs = d[d["quality"] == 1]["label"].value_counts().to_dict() if "quality" in d else d["label"].value_counts().to_dict()
            out.append({"name": os.path.basename(p), "rows": len(d), "good": good, "labels": labs,
                        "kb": round(os.path.getsize(p) / 1024, 1)})
        except Exception as e:
            out.append({"name": os.path.basename(p), "rows": 0, "good": 0, "labels": {}, "kb": 0, "error": str(e)[:60]})
    m = os.path.join(MODELS, "metrics.json")
    return {"files": out, "metrics": json.load(open(m)) if os.path.exists(m) else None,
            "dataset": os.path.exists(os.path.join(args.data, "processed", "dataset.csv"))}


SLOTS = {"base": ("0-8 people base model", os.path.join(args.data, "external", "base_0_8", "models")),
         "public": ("Public data only", os.path.join(args.data, "external", "wicount", "models")),
         "combined": ("Custom selection", os.path.join(args.data, "external", "combined", "models")),
         "own": ("My own recordings only", os.path.join(args.data, "external", "own", "models"))}


def slot_info(key):
    label, d = SLOTS[key]
    f = os.path.join(d, "model.joblib")
    if not os.path.exists(f):
        return {"key": key, "label": label, "exists": False}
    import joblib
    b = joblib.load(f)
    act = os.path.join(MODELS, "model.joblib")
    return {"key": key, "label": label, "exists": True, "source": b.get("source"), "normalized": bool(b.get("normalized")),
            "trained": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(f))),
            "active": os.path.exists(act) and filecmp.cmp(f, act, shallow=False)}


@app.get("/api/models")
def models():
    return {"models": [slot_info(k) for k in SLOTS]}


@app.post("/api/models/{key}/activate")
def activate(key: str):
    """Use a saved model on the Testing page. The Testing page reloads it automatically."""
    if key not in SLOTS:
        return {"ok": False, "error": "unknown model"}
    src = os.path.join(SLOTS[key][1], "model.joblib")
    if not os.path.exists(src):
        return {"ok": False, "error": "that model has not been trained yet"}
    os.makedirs(MODELS, exist_ok=True)
    for f in ("model.joblib", "metrics.json"):
        if os.path.exists(os.path.join(SLOTS[key][1], f)):
            shutil.copy2(os.path.join(SLOTS[key][1], f), os.path.join(MODELS, f))
    return {"ok": True}


def run_steps(steps, save_to=None):
    P.update(running=True, log="")
    for name, script, *extra in steps:
        P["log"] += f"\n$ {name}\n"
        pr = subprocess.Popen([sys.executable, os.path.join(ROOT, script), *extra], cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        for line in pr.stdout:
            P["log"] += line
        if pr.wait() != 0:
            P["log"] += "\nFAILED\n"; break
    else:
        if save_to and os.path.exists(os.path.join(MODELS, "model.joblib")):          # keep a copy in the model library
            os.makedirs(save_to, exist_ok=True)
            for f in ("model.joblib", "metrics.json"):
                if os.path.exists(os.path.join(MODELS, f)):
                    shutil.copy2(os.path.join(MODELS, f), os.path.join(save_to, f))
            P["log"] += "\nSaved to the model library as 'My own recordings only'.\n"
    P["running"] = False


@app.post("/api/pipeline/{what}")
def pipeline(what: str):
    if P["running"]:
        return {"ok": False, "error": "a pipeline step is already running"}
    steps = {"base": [("build the 0-8 people base model (public RadioPoints, one class per head-count)",
                       "step3_model_training_and_dashboard/build_combined_model.py", "--datasets", "radiopoints", "--files", "", "--no-zones",
                       "--slot", "base_0_8", "--source", "0-8 people base model (public RadioPoints, 3 rooms, Intel 5300)")],
             "public": [("build the model from the public WiCount data", "step3_model_training_and_dashboard/build_public_model.py")],
             "combined": [("public data + my data (sensor 1)", "step3_model_training_and_dashboard/build_combined_model.py")],
             "build": [("step 2: build dataset", "step2_data_pipeline/build_dataset.py")],
             "train": [("step 3: train model", "step3_model_training_and_dashboard/train_csv.py")],
             "both": [("step 2: build dataset", "step2_data_pipeline/build_dataset.py"),
                      ("step 3: train model", "step3_model_training_and_dashboard/train_csv.py")]}.get(what)
    if not steps:
        return {"ok": False, "error": "unknown step"}
    threading.Thread(target=run_steps, args=(steps, SLOTS['own'][1] if what in ('train', 'both') else None), daemon=True).start()
    return {"ok": True}


@app.get("/api/sources")
def sources():
    """Everything the model can be trained on: the public dataset + every recorded sheet (each one is a checkbox on the Training page)."""
    pub_raw = glob.glob(os.path.join(args.data, "external", "wicount", "raw", "sheet_wicount_*.csv"))
    out = []
    for f in sorted(glob.glob(os.path.join(RAW, "sheet_*.csv"))):
        nm = os.path.basename(f)
        try:
            d = pd.read_csv(f)
        except Exception:
            continue
        g = d[d["quality"] == 1] if "quality" in d.columns else d
        if not len(g):
            continue
        ppl = sorted({int(x) for x in g["people"].dropna()}) if "people" in g.columns else []
        out.append({"name": nm, "kind": "calibration" if nm.startswith("sheet_multi_cal_") else "correction" if nm.startswith("sheet_multi_corr_") else "recording",
                    "rows": int(len(g)), "people": ppl, "labels": sorted(g["label"].astype(str).unique())[:4],
                    "legacy": not any(c.startswith("csi_dif") for c in d.columns), "no_people": not ppl,
                    "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(f)))})
    rp_raw = glob.glob(os.path.join(args.data, "external", "radiopoints", "raw", "sheet_radiopoints_*.csv"))
    return {"external": [
                {"id": "wicount", "name": "Public WiCount dataset", "default": False,
                 "note": "ESP32-S3 · 0 to 3 people · 15 recordings · downloaded on first use (9 MB)"},
                {"id": "radiopoints", "name": "Public RadioPoints crowd-counting dataset (0-8 people)", "default": True,
                 "note": "Intel 5300 Wi-Fi card (not ESP32) · 0 to 8 people · 3 rooms · 26 recordings · downloaded on first use (87 MB). "
                         "Different hardware: best together with “Adapt to my room”."}],
            "files": out, "baseline": load_baseline() is not None}


class DelSheets(BaseModel):
    names: list[str]


@app.post("/api/sheets/delete")
def delete_sheets(r: DelSheets):
    """Remove recordings from the training list. They are moved to data/trash/ (not erased) so a mistake can be undone by moving them back."""
    trash = os.path.join(args.data, "trash"); os.makedirs(trash, exist_ok=True)
    n = 0
    for nm in r.names:
        f = os.path.join(RAW, nm)
        if re.fullmatch(r"sheet_[A-Za-z0-9_.\-]+\.csv", nm) and not CF.is_external(nm) and os.path.isfile(f) and not (R["state"] == "running" and R.get("path") == f):
            shutil.move(f, os.path.join(trash, nm)); n += 1
    return {"ok": True, "removed": n}


class TrainSel(BaseModel):
    external: list[str] = ["wicount"]
    files: list[str] = []
    normalize: bool = False
    activate: bool = False          # switch the Testing page to the new model when done (default: keep the current one)


@app.post("/api/train_selected")
def train_selected(r: TrainSel):
    """Train on exactly the data the user ticked. Public only / public + sheets / sheets only."""
    if P["running"]:
        return {"ok": False, "error": "a pipeline step is already running"}
    names = [f for f in r.files if re.fullmatch(r"sheet_[A-Za-z0-9_.\-]+\.csv", f) and os.path.isfile(os.path.join(RAW, f))]
    ext = [x for x in r.external if x in ("wicount", "radiopoints")]
    if not ext and not names:
        return {"ok": False, "error": "tick at least one data source"}
    if r.normalize and not os.path.exists(BASE_PATH):
        return {"ok": False, "error": "the room-baseline option needs 'Calibrate empty room' first"}
    if ext == ["wicount"] and not names:
        step = [("train on the public data", "step3_model_training_and_dashboard/build_public_model.py", *(["--normalize"] if r.normalize else []),
                 *([] if r.activate else ["--no-install"]))]
    else:
        step = [("train on the selected data", "step3_model_training_and_dashboard/build_combined_model.py", "--files", ",".join(names),
                 "--datasets", ",".join(ext), *(["--normalize"] if r.normalize else []), *([] if r.activate else ["--no-install"]))]
    threading.Thread(target=run_steps, args=(step,), daemon=True).start()
    return {"ok": True}


@app.get("/api/pipeline/log")
def plog(): return P


if __name__ == "__main__":
    print(f"sensors: {ports if ports else 'NONE FOUND'}")
    try:                                              # list this computer's IPv4 addresses so you can open the app from another device
        import socket
        ips = []
        for fam, _, _, _, sa in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if not sa[0].startswith("127.") and sa[0] not in ips:
                ips.append(sa[0])
        if not ips:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
                so.connect(("10.255.255.255", 1)); ips = [so.getsockname()[0]]
    except Exception:
        ips = []
    print("\nOpen (one site, two pages: /training = record + train, /testing = live prediction):")
    for ip in (ips if args.host == "0.0.0.0" else ["127.0.0.1"]) or ["127.0.0.1"]:
        print(f"   http://{ip}:{args.http}/")
    print()
    for k, p in enumerate(ports):
        threading.Thread(target=(lambda k=k: demo_reader(k)) if args.demo else (lambda k=k, p=p: reader(k, p)), daemon=True).start()
    if not args.demo:
        threading.Thread(target=scan_loop, daemon=True).start()          # hot-plug: detect newly attached / removed ESP32s
    threading.Thread(target=tick_loop, daemon=True).start()
    uvicorn.run(app, host=args.host, port=args.http, log_level="warning")
