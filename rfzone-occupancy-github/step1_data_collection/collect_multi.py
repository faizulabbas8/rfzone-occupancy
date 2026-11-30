#!/usr/bin/env python3
"""Record 1..N ESP32 nodes together into ONE labeled sheet CSV (one row per second).

  .venv/bin/python step1_data_collection/collect_multi.py --label empty \
      --ports /dev/serial/by-path/pci-0000:00:14.0-usb-0:1:1.0-port0 /dev/serial/by-path/pci-0000:00:14.0-usb-0:8:1.0-port0

Node k = k-th port given. Output data/raw/sheet_multi_<time>.csv with columns
  time,label, then for each node n1,n2..: n_pkts_nK, rssi_mean_nK, rssi_std_nK, csi_mean_nK, csi_var_nK
A node with no packets in a second gets n_pkts=0 and blank values (step 2 drops such rows).
Stop with Ctrl-C or --duration SECONDS. Each port can be held by only one program (close labeler.html).
"""
import argparse, csv, os, statistics as st, threading, time
import serial

ap = argparse.ArgumentParser()
ap.add_argument("--ports", nargs="+", required=True)
ap.add_argument("--label", required=True)
ap.add_argument("--baud", type=int, default=921600)
ap.add_argument("--duration", type=float, default=0, help="seconds; 0 = until Ctrl-C")
ap.add_argument("--outdir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "raw"))
a = ap.parse_args()

N = len(a.ports)
bufs = [[] for _ in range(N)]
lock = threading.Lock()
stop = threading.Event()
status = [""] * N


def reader(k, port):
    while not stop.is_set():
        try:
            ser = serial.Serial(port, a.baud, timeout=1)
            status[k] = "ok"
            while not stop.is_set():
                line = ser.readline().decode(errors="ignore").strip()
                if line.startswith("#"):
                    status[k] = line[:60]
                    continue
                f = line.split(",")
                if f[0] != "D" or len(f) < 58:
                    continue
                try:
                    r = int(f[3]); amps = [float(x) for x in f[6:58]]
                except ValueError:
                    continue
                with lock:
                    bufs[k].append((r, amps))
        except Exception as e:
            status[k] = f"port error: {e}"[:60]
            time.sleep(2)


def summ(win):
    if not win:
        return [0, "", "", "", ""]
    rs = [w[0] for w in win]
    cm = st.mean(st.mean(w[1]) for w in win)
    cv = st.mean(st.pvariance([w[1][i] for w in win]) for i in range(52)) if len(win) > 1 else 0.0
    return [len(win), f"{st.mean(rs):.1f}", f"{st.pstdev(rs) if len(rs) > 1 else 0.0:.2f}", f"{cm:.2f}", f"{cv:.2f}"]


os.makedirs(a.outdir, exist_ok=True)
path = os.path.join(a.outdir, f"sheet_multi_{time.strftime('%Y%m%d_%H%M%S')}.csv")
f = open(path, "w", newline=""); w = csv.writer(f)
w.writerow(["time", "label"] + [f"{c}_n{k+1}" for k in range(N) for c in ("n_pkts", "rssi_mean", "rssi_std", "csi_mean", "csi_var")])
for k, p in enumerate(a.ports):
    threading.Thread(target=reader, args=(k, p), daemon=True).start()
print(f"recording label='{a.label}' from {N} node(s) -> {path}  (Ctrl-C to stop)")
t0 = time.time(); rows = 0
try:
    while not a.duration or time.time() - t0 < a.duration:
        time.sleep(1)
        with lock:
            wins, bufs[:] = list(bufs), [[] for _ in range(N)]
        row = [time.strftime("%H:%M:%S"), a.label]
        for win in wins:
            row += summ(win)
        w.writerow(row); f.flush(); rows += 1
        print(f"{row[0]} " + " | ".join(f"n{k+1}: {len(wins[k]):3d} pk rssi {row[3+5*k]:>5}" for k in range(N)) +
              ("   " + "; ".join(s for s in status if s != "ok") if any(s != "ok" for s in status) else ""))
except KeyboardInterrupt:
    pass
stop.set(); f.close()
print(f"\nsaved {rows} rows -> {path}")
