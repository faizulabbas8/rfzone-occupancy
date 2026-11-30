#!/usr/bin/env python3
"""Live view + dataset logger for the serial CSI node.

  python3 step1_data_collection/collect.py --port /dev/ttyUSB0 --label empty        # manual label
  python3 step1_data_collection/collect.py --calibrate 30 --auto                    # auto label from RSSI+CSI

Outputs (data/raw/):
  raw_<ts>.csv      every frame: time,label,rssi,noise,ch,amp0..amp51
  sheet_<ts>.csv    1 row per WINDOW seconds -> import into Google Sheets (File > Import > Upload)

Auto label: first --calibrate seconds must be an EMPTY room. Then each window gets a score
  score = max(csi_var / base_csi_var, k * |rssi_mean - base_rssi| / base_rssi_std)
and label EMPTY (<T1) / PARTIAL (<T2) / FULL. Thresholds are starting points; tune on your own data.
"""
import argparse, csv, os, statistics as st, sys, time
import serial

p = argparse.ArgumentParser()
p.add_argument("--port", default="/dev/ttyUSB0")
p.add_argument("--baud", type=int, default=921600)
p.add_argument("--label", default="unlabeled", help="manual label written to every row")
p.add_argument("--auto", action="store_true", help="derive label from RSSI+CSI vs baseline")
p.add_argument("--calibrate", type=float, default=30, help="seconds of empty-room baseline (auto)")
p.add_argument("--window", type=float, default=1.0)
p.add_argument("--t1", type=float, default=2.0)
p.add_argument("--t2", type=float, default=5.0)
a = p.parse_args()

os.makedirs(os.path.join(os.path.dirname(__file__), "..", "data", "raw"), exist_ok=True)
ts = time.strftime("%Y%m%d_%H%M%S")
d = os.path.join(os.path.dirname(__file__), "..", "data", "raw")
raw_f = open(f"{d}/raw_{ts}.csv", "w", newline=""); raw = csv.writer(raw_f)
sh_f = open(f"{d}/sheet_{ts}.csv", "w", newline=""); sh = csv.writer(sh_f)
raw.writerow(["time", "label", "rssi", "noise", "channel"] + [f"a{i}" for i in range(52)])
sh.writerow(["time", "label", "n_pkts", "rssi_mean", "rssi_std", "csi_mean", "csi_var", "score"])

ser = serial.Serial(a.port, a.baud, timeout=1)
ser.dtr = False; ser.rts = False
print(f"reading {a.port} @ {a.baud}; Ctrl-C to stop. Files in {d}/")

win, wstart, t0 = [], time.time(), time.time()
base = None; cal = []

def summarize(win):
    rs = [w[0] for w in win]
    amps = [w[1] for w in win]                       # per-frame mean amplitude
    sub = [w[2] for w in win]                        # per-frame amplitude vector
    # temporal variance of each subcarrier across the window, averaged -> motion sensitivity
    k = len(sub[0]); tv = 0.0
    if len(sub) > 1:
        tv = st.mean(st.pvariance([s[i] for s in sub]) for i in range(k))
    return (len(win), st.mean(rs), st.pstdev(rs) if len(rs) > 1 else 0.0, st.mean(amps), tv)

try:
    while True:
        line = ser.readline().decode(errors="ignore").strip()
        if line.startswith("#"):
            print(line); continue
        f = line.split(",")
        if f[0] != "D" or len(f) < 6 + 52:
            continue
        try:
            rssi, noise, ch = int(f[3]), int(f[4]), int(f[5]); amps = [float(x) for x in f[6:58]]
        except ValueError:
            continue
        now = time.time()
        label = a.label
        if a.auto:
            label = "CALIBRATING" if base is None else label
        raw.writerow([f"{now:.3f}", label, rssi, noise, ch] + amps)
        win.append((rssi, st.mean(amps), amps))
        if now - wstart >= a.window and win:
            n, rm, rsd, cm, cv = summarize(win)
            score = ""
            if a.auto:
                if base is None:
                    cal.append((rm, cv))
                    if now - t0 >= a.calibrate and len(cal) > 3:
                        base = (st.mean(c[0] for c in cal), max(st.pstdev([c[0] for c in cal]), 0.5),
                                max(st.mean(c[1] for c in cal), 1e-3))
                        print(f"# baseline: rssi {base[0]:.1f}±{base[1]:.1f}, csi_var {base[2]:.2f}")
                else:
                    score = max(cv / base[2], 3 * abs(rm - base[0]) / base[1] / 3)
                    label = "EMPTY" if score < a.t1 else "PARTIAL" if score < a.t2 else "FULL"
                    score = f"{score:.2f}"
                if base is None: label = "CALIBRATING"
            sh.writerow([time.strftime("%H:%M:%S"), label, n, f"{rm:.1f}", f"{rsd:.2f}", f"{cm:.2f}", f"{cv:.2f}", score])
            raw_f.flush(); sh_f.flush()
            bar = "#" * int(min(cm, 60))
            print(f"{time.strftime('%H:%M:%S')} {label:11s} pkts={n:3d} rssi={rm:6.1f}±{rsd:4.2f} "
                  f"csi={cm:6.2f} var={cv:7.2f} {score:>5s} {bar}")
            win, wstart = [], now
except KeyboardInterrupt:
    print("\nstopped.")
