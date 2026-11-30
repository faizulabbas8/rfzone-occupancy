#!/usr/bin/env python3
"""STEP 3b - live dashboard: ESP32 serial stream -> 1 s windows -> rolling features -> model -> web page.

  python3 step3_model_training_and_dashboard/live_dashboard/app.py --port /dev/ttyUSB0
  python3 step3_model_training_and_dashboard/live_dashboard/app.py --demo        # no hardware, fake data
Then open http://localhost:8000
The features are computed exactly like step2 (build_dataset.py): per-second summary, then rolling
mean/std over the last WIN seconds. Feature names come from the saved model, so they cannot drift.
"""
import argparse, os, random, statistics as st, threading, time
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "..", "step2_data_pipeline"))   # fusion.py (saved models)
from collections import deque
import joblib, pandas as pd, uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--port", default="/dev/ttyUSB0"); ap.add_argument("--baud", type=int, default=921600)
ap.add_argument("--model", default=os.path.join(HERE, "..", "..", "data", "models", "model.joblib"))
ap.add_argument("--win", type=int, default=5, help="must equal --win used in build_dataset.py")
ap.add_argument("--http", type=int, default=8000); ap.add_argument("--demo", action="store_true")
args = ap.parse_args()

S = {"label": "waiting for data", "probs": {}, "rssi": None, "csi_mean": None, "csi_var": None,
     "pkts": 0, "history": [], "connected": False, "error": "", "model": False, "demo": args.demo}
bundle = None
if os.path.exists(args.model):
    bundle = joblib.load(args.model); S["model"] = True
roll = {k: deque(maxlen=args.win) for k in ("rssi_mean", "csi_mean", "csi_var")}


def process(n, rssi_mean, rssi_std, csi_mean, csi_var):
    """One 1-second row -> features -> prediction (same maths as step2)."""
    row = {"n_pkts": n, "rssi_mean": rssi_mean, "rssi_std": rssi_std, "csi_mean": csi_mean, "csi_var": csi_var}
    for k in roll:
        roll[k].append(row[k])
        row[f"{k}_avg"] = st.mean(roll[k])
        row[f"{k}_std"] = st.stdev(roll[k]) if len(roll[k]) > 1 else 0.0
    S.update(rssi=round(rssi_mean, 1), csi_mean=round(csi_mean, 2), csi_var=round(csi_var, 2), pkts=n)
    if bundle is not None and n >= 5:
        X = pd.DataFrame([row])[bundle["features"]]
        p = bundle["model"].predict_proba(X)[0]
        S["probs"] = {c: round(float(v), 3) for c, v in zip(bundle["model"].classes_, p)}
        S["label"] = max(S["probs"], key=S["probs"].get)
    elif bundle is None:
        S["label"] = "no model yet (run step 3 training)"
    S["history"] = (S["history"] + [{"t": time.strftime("%H:%M:%S"), "rssi": S["rssi"], "csi": S["csi_mean"],
                                       "var": S["csi_var"], "label": S["label"]}])[-300:]


def serial_loop():
    import serial
    while True:
        try:
            ser = serial.Serial(args.port, args.baud, timeout=1); S["connected"] = True; S["error"] = ""
            win, t0 = [], time.time()
            while True:
                f = ser.readline().decode(errors="ignore").strip().split(",")
                if f[0] == "D" and len(f) >= 58:
                    try:
                        win.append((int(f[3]), [float(x) for x in f[6:58]]))
                    except ValueError:
                        continue
                if time.time() - t0 >= 1 and win:
                    rs = [w[0] for w in win]
                    cm = st.mean(st.mean(w[1]) for w in win)
                    cv = st.mean(st.pvariance([w[1][i] for w in win]) for i in range(52)) if len(win) > 1 else 0.0
                    process(len(win), st.mean(rs), st.pstdev(rs) if len(rs) > 1 else 0.0, cm, cv)
                    win, t0 = [], time.time()
        except Exception as e:                      # port busy / unplugged: keep retrying
            S["connected"] = False; S["error"] = str(e); time.sleep(2)


def demo_loop():
    S["connected"] = True
    states = [(-50, 1), (-54, 6), (-60, 15)]
    while True:
        r, v = states[int(time.time() // 20) % 3]
        process(20, r + random.gauss(0, 1.5), 1.0, 20 + random.gauss(0, 1), max(0, v + random.gauss(0, 1.5)))
        time.sleep(1)


app = FastAPI()
@app.get("/")
def index(): return FileResponse(os.path.join(HERE, "index.html"))
@app.get("/api/state")
def state(): return S

if __name__ == "__main__":
    threading.Thread(target=demo_loop if args.demo else serial_loop, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=args.http, log_level="warning")
