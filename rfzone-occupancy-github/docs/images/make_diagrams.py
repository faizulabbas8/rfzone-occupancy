"""Draws the cluster architecture, sensor fusion, data and accuracy images (PNG) next to this file.
Run from anywhere: .venv/bin/python docs/images/make_diagrams.py
"""
import json
import time
import urllib.request
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

OUT = Path(__file__).resolve().parent
DATA = OUT.parent.parent / "data"
INK, MUTED = "#17212b", "#52606d"
MASTER, SLAVE, ROUTER, PC, FUSE = "#dbeafe", "#dcfce7", "#fef3c7", "#ede9fe", "#ffe4e6"
BLUE, GREEN, AMBER = "#1d4ed8", "#15803d", "#b45309"


def canvas(w, h, title):
    fig = plt.figure(figsize=(w / 10, h / 10), dpi=170)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w); ax.set_ylim(0, h); ax.axis("off")
    ax.text(w / 2, h - 4, title, ha="center", va="center", fontsize=19, weight="bold", color=INK)
    return fig, ax


def box(ax, x, y, w, h, head, lines=(), fill="#fff", size=10):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=1.5", fc=fill, ec=INK, lw=1.3))
    if not lines:
        ax.text(x + w / 2, y + h / 2, head, ha="center", va="center", fontsize=size + 1.5, weight="bold", color=INK, linespacing=1.4)
        return
    ax.text(x + w / 2, y + h - 3, head, ha="center", va="center", fontsize=size + 2, weight="bold", color=INK)
    ax.text(x + w / 2, y + (h - 5) / 2, "\n".join(lines), ha="center", va="center", fontsize=size, color=INK, linespacing=1.6)


def arrow(ax, a, b, color=INK, dashed=False, label=None, at=None, both=False):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="<|-|>" if both else "-|>", mutation_scale=16, lw=2, color=color,
                                 linestyle=(0, (4, 3)) if dashed else "-", shrinkA=2, shrinkB=2))
    if label:
        x, y = at or ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        ax.text(x, y, label, ha="center", va="center", fontsize=9.5, color=color, weight="bold",
                bbox=dict(fc="white", ec="none", pad=2.5), linespacing=1.4)


def architecture():
    fig, ax = canvas(160, 100, "RF-Zone cluster in the lab: ESP32-S3 master + 2 ESP32 slaves")
    box(ax, 62, 74, 36, 15, "Wi-Fi router / hotspot", ["2.4 GHz, one channel", "source of the measured frames"], ROUTER)
    ax.add_patch(FancyBboxPatch((2.8, 14), 98, 56.5, boxstyle="round,pad=0,rounding_size=2", fc="#f8fafc", ec=MUTED, lw=2, zorder=0))
    ax.text(19.5, 68.3, "LAB (large): all 3 sensors", ha="center", va="center", fontsize=12.5, weight="bold", color=MUTED)
    for y, n in ((43, 2), (17, 3)):
        box(ax, 5, y, 39, 22, f"SLAVE  node {n}",
            ["ESP32, 5 V USB adapter", "measures CSI: 52 subcarriers", "+ RSSI, noise, channel", "about 10 frames/s to master"], SLAVE)
    box(ax, 62, 30, 36, 30, "MASTER  node 1",
        ["ESP32-S3,  about 20 frames/s", "measures its own CSI", "beacons once a second", "numbers slaves 2, 3", "forwards slave frames"], MASTER)
    box(ax, 118, 30, 38, 30, "Lab PC (server)",
        ["webapp/server.py", "sends HOST every 2 s", "1-second features", "sensor fusion + model", "web page on port 8000"], PC)
    box(ax, 118, 4, 38, 14, "Laptop browser", ["http://<server-IP>:8000/"], "#f1f5f9")
    arrow(ax, (44, 52), (62, 48), GREEN, True, "ESP-NOW\nradio", (53, 56), True)
    arrow(ax, (44, 29), (62, 36), GREEN, True, "ESP-NOW\nradio", (53, 27), True)
    arrow(ax, (62, 82), (32, 65), AMBER, True, "Wi-Fi frames", (46, 77))
    arrow(ax, (80, 74), (80, 60), AMBER, True, "Wi-Fi frames")
    ax.plot([62, 1.2, 1.2], [87, 87, 28], color=AMBER, lw=2, ls=(0, (4, 3)))
    arrow(ax, (1.2, 28), (5, 28), AMBER)
    arrow(ax, (98, 45), (118, 45), BLUE, False, "UART over\nUSB cable\n921600 baud", (108, 45), True)
    arrow(ax, (137, 30), (137, 18), MUTED, False, "network (HTTP)", both=True)
    ax.text(54, 7, "Solid blue = wire (only master to lab PC)\nDashed green = board-to-board radio, no wires\n"
            "Dashed amber = router frames each board measures", fontsize=10.5, color=INK, va="center", linespacing=1.8)
    fig.savefig(OUT / "01_architecture.png"); plt.close(fig)


def fusion():
    fig, ax = canvas(160, 104, "Sensor fusion in the lab: three boards, one answer")
    for x, n, name, c in ((6, 1, "Master", MASTER), (60, 2, "Slave", SLAVE), (114, 3, "Slave", SLAVE)):
        box(ax, x, 80, 40, 14, f"Node {n} ({name})", ["raw frames: RSSI + 52 amplitudes"], c)
        box(ax, x, 56, 40, 17, f"1 s features _n{n}",
            ["n_pkts, rssi_mean, rssi_std", "csi_mean, var, vmed, vp90", "csi_dif, csi_rng  + rolling"], c)
        arrow(ax, (x + 20, 80), (x + 20, 73))
    box(ax, 6, 31, 66, 16, "A. Feature-level fusion", ["for each feature, across the nodes:", "mean, max, min  (fuse_* columns)"], FUSE)
    box(ax, 88, 31, 66, 16, "B. Per-node models", ["one model for node 1, node 2, node 3", "their outputs are averaged"], FUSE)
    for x in (26, 80, 134):
        arrow(ax, (x, 56), (39, 47), MUTED)
        arrow(ax, (x, 56), (121, 47), MUTED)
    box(ax, 6, 14, 66, 10, "Joint model (all node + fused columns)", fill=FUSE)
    arrow(ax, (39, 31), (39, 24))
    box(ax, 62, 1, 36, 9, "fused: (joint + per-node) / 2", fill=PC)
    arrow(ax, (50, 14), (66, 10)); arrow(ax, (121, 31), (94, 10))
    box(ax, 112, 1, 42, 9, "Zone + people count", fill=ROUTER)
    arrow(ax, (98, 5.5), (112, 5.5))
    ax.text(121, 21, "If a node is offline:\nonly the live per-node\nmodels are averaged", ha="left", va="center",
            fontsize=10, color="#9f1239", weight="bold", linespacing=1.5)
    ax.text(6, 6, "Used for zone and people count.\nTraining also scores a plain model\n(no fusion) for comparison.",
            va="center", fontsize=9.5, color=MUTED, linespacing=1.5)
    ax.text(121, 14.5, "Today's trained model: nodes 1 + 2.\nRecord with node 3, then retrain.", ha="left", va="center",
            fontsize=9.5, color=INK, linespacing=1.5)
    fig.savefig(OUT / "02_sensor_fusion.png"); plt.close(fig)


def data_format():
    fig, ax = canvas(160, 82, "Data on each link")
    rows = [
        ("Slave to master: ESP-NOW message (at most 250 bytes)", GREEN,
         [("magic\nRZ2", 10), ("type", 8), ("cluster\nid", 12), ("chip", 12), ("node", 8), ("seq", 9), ("ms", 9), ("rssi", 8),
          ("noise", 8), ("ch", 7), ("amp[0..51]\namplitude x 10", 31)]),
        ("Master to lab PC: its own frame (text line)", BLUE,
         [("D", 6), ("seq", 12), ("ms", 12), ("rssi", 11), ("noise", 11), ("channel", 13), ("amp0 ... amp51", 57)]),
        ("Master to lab PC: a slave's frame (text line)", BLUE,
         [("S", 6), ("node", 9), ("mac", 13), ("chip", 12), ("seq", 9), ("ms", 9), ("rssi", 9), ("noise", 10), ("channel", 13),
          ("amp0 ... amp51", 32)]),
    ]
    for i, (head, color, cells) in enumerate(rows):
        y = 55 - i * 20
        ax.text(19, y + 12.5, head, fontsize=12, weight="bold", color=color, va="center")
        x = 19
        for text, w in cells:
            ax.add_patch(plt.Rectangle((x, y), w, 9, fc=SLAVE if color == GREEN else MASTER, ec=INK, lw=1))
            ax.text(x + w / 2, y + 4.5, text, ha="center", va="center", fontsize=9.5, color=INK)
            x += w
    ax.text(80, 5, "Frame cap 25 per second per node; the boards request traffic at 20 per second.", ha="center", fontsize=11, color=MUTED)
    fig.savefig(OUT / "03_data_format.png"); plt.close(fig)


def recorded(seconds=300):
    """signals of all three nodes: the largest training sheet that has node 3, otherwise an unlabelled capture from the running
    server, kept in recorded_3_nodes.csv (it is not training data; delete it to capture again)"""
    sheets = [p for p in (DATA / "raw").glob("sheet_*.csv") if "n_pkts_n3" in p.open().readline()]
    if sheets:
        path = max(sheets, key=lambda p: p.stat().st_size)
        d, source = pd.read_csv(path), path.name
        cols = (("rssi_mean", "Signal strength, RSSI (dBm)"), ("csi_mean", "Mean CSI amplitude"), ("csi_var", "CSI variance"))
    else:
        path = OUT / "recorded_3_nodes.csv"
        if not path.exists():
            rows = []
            for t in range(seconds):
                nodes = json.load(urllib.request.urlopen("http://127.0.0.1:8000/api/state", timeout=8))["nodes"]
                rows.append({"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                             **{f"{k}_n{i}": x[k] for i, x in enumerate(nodes, 1) for k in ("n", "rssi", "csi", "var")}})
                time.sleep(1)
            pd.DataFrame(rows).to_csv(path, index=False)
        d = pd.read_csv(path)
        source = f"{d.time.iloc[0]} to {d.time.iloc[-1][-8:]}, no zone labels"
        cols = (("rssi", "Signal strength, RSSI (dBm)"), ("csi", "Mean CSI amplitude"), ("var", "CSI variance"))
    fig, axes = plt.subplots(3, 1, figsize=(15, 11), dpi=150, sharex=True)
    fig.suptitle(f"Recorded signals, all 3 nodes ({source})", fontsize=18, weight="bold", color=INK)
    for ax, (col, title) in zip(axes, cols):
        for i, name, c in ((1, "node 1 (S3 master)", BLUE), (2, "node 2 (slave)", "#ea580c"), (3, "node 3 (slave)", GREEN)):
            ax.plot(range(len(d)), d[f"{col}_n{i}"], color=c, lw=1.2, label=name)
        ax.set_title(title, fontsize=12); ax.spines[["top", "right"]].set_visible(False)
    axes[0].legend(frameon=False, ncol=3, loc="best"); axes[2].set_xlabel("row (about 1 per second)")
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(OUT / "04_recorded_data.png"); plt.close(fig)
    print("recorded:", source, len(d), {f"n{i}": int(d.filter(like=f"_n{i}").notna().all(axis=1).sum()) for i in (1, 2, 3)})


def overlap():
    """held-out rows of each zone that also appear, value for value, in the training rows"""
    d = pd.read_csv(DATA / "processed" / "dataset.csv")
    last = {z: list(dict.fromkeys(g["session"]))[-1] for z, g in d.groupby("label")}
    cols = [c for c in d.columns if c.startswith(("rssi_mean_n", "csi_mean_n", "csi_var_n")) and c[-3:-1] == "_n"]
    train = set(map(tuple, d.loc[~d["session"].isin(last.values()), cols].round(3).values))
    return {z: (sum(tuple(r) in train for r in d.loc[d["session"] == s, cols].round(3).values), int((d["session"] == s).sum()))
            for z, s in last.items()}


def accuracy():
    m = json.loads((DATA / "models" / "metrics.json").read_text())
    f, p, rep = m["fusion"], m["people"], m["report"]
    zones = m["confusion"]["labels"]
    fig, axes = plt.subplots(2, 3, figsize=(18, 10.5), dpi=150)
    fig.suptitle(f"Fused model accuracy: nodes 1 + 2 ({m['train_rows']} training, {m['test_rows']} test seconds). Node 3 not yet recorded.",
                 fontsize=18, weight="bold", color=INK)

    def bars(ax, names, values, title, fmt, top, color="#64748b"):
        b = ax.bar(names, values, color=color)
        ax.bar_label(b, fmt=fmt, padding=2); ax.set_ylim(0, top); ax.set_title(title, fontsize=12, color=INK)
        ax.spines[["top", "right"]].set_visible(False)

    z = f["zone_balanced_accuracy"]
    keys = ["n1", "n2", "n3", "plain", "fused"]
    names = ["node 1", "node 2", "node 3", "1+2\nplain", "1+2\nFUSED"]
    b = axes[0, 0].bar(names, [z.get(k, 0) * 100 for k in keys], color=["#94a3b8"] * 4 + [BLUE])
    axes[0, 0].bar_label(b, labels=[f"{z[k] * 100:.1f}%" if k in z else "no data" for k in keys], padding=2)
    axes[0, 0].set_ylim(0, 100); axes[0, 0].set_title("Zone: balanced accuracy", fontsize=12, color=INK)
    axes[0, 0].spines[["top", "right"]].set_visible(False)
    axes[0, 0].axhline(50, color="#be123c", ls="--", lw=1.2, label="50% = guessing"); axes[0, 0].legend(frameon=False)

    ax = axes[0, 1]
    cm = m["confusion"]["matrix"]; short = [z.replace("_", "\n") for z in zones]
    ax.imshow(cm, cmap="Blues")
    for i, row in enumerate(cm):
        for j, v in enumerate(row):
            ax.text(j, i, v, ha="center", va="center", fontsize=17, color="white" if v > max(map(max, cm)) / 2 else INK)
    ax.set_xticks(range(len(short)), short); ax.set_yticks(range(len(short)), short)
    ax.set_xlabel("predicted"); ax.set_ylabel("true"); ax.set_title("Zone: confusion matrix, fused (seconds)", fontsize=12, color=INK)

    ax = axes[0, 2]
    for i, (key, label, c) in enumerate((("precision", "precision", BLUE), ("recall", "recall", "#ea580c"), ("f1-score", "F1", GREEN))):
        b = ax.bar([j + (i - 1) * 0.27 for j in range(len(zones))], [rep[z][key] * 100 for z in zones], 0.25, color=c, label=label)
        ax.bar_label(b, fmt="%.0f", padding=2, fontsize=9)
    ax.set_xticks(range(len(zones)), short); ax.set_ylim(0, 130); ax.legend(frameon=False, ncol=3, loc="upper center")
    ax.set_yticks(range(0, 101, 20)); ax.set_title("Zone: per class, fused (%)", fontsize=12, color=INK); ax.spines[["top", "right"]].set_visible(False)

    bars(axes[1, 0], ["exact\ncount", "within\n1 person"], [p["exact"] * 100, p["within1"] * 100], "People count, fused: share correct", "%.1f%%", 100, "#7c3aed")
    bars(axes[1, 1], ["1+2 plain", "1+2 FUSED"], [f["people_mae"]["plain"], f["people_mae"]["fused"]],
         "People count: average error before rounding\n(people, lower is better)", "%.2f", 0.8, "#7c3aed")

    ax = axes[1, 2]; ax.axis("off")
    o = overlap()
    text = "READ BEFORE QUOTING\n\nTest rows also found in training:\n" + "".join(
        f"  {z.replace('_', ' ')}: {n} of {t}\n" for z, (n, t) in o.items())
    if any(n for n, _ in o.values()):
        text += "\nScores that include these rows\nare not a fair test."
    text += (f"\n\nPlain accuracy {rep['accuracy'] * 100:.1f}% is inflated by\nclass imbalance: use balanced accuracy.\n\n"
             "No empty-room class and no\nnode 3 recordings yet.")
    ax.text(0, 0.98, text, va="top", fontsize=13, color="#9f1239", linespacing=1.5)
    fig.tight_layout(rect=(0, 0, 1, 0.95), h_pad=3)
    fig.savefig(OUT / "05_accuracy.png"); plt.close(fig)
    print(o)


def live(seconds=120):
    """real readings of all three boards from the running server, kept in live_3_nodes.csv (delete it to sample again)"""
    path = OUT / "live_3_nodes.csv"
    if not path.exists():
        rows = []
        for t in range(seconds):
            nodes = json.load(urllib.request.urlopen("http://127.0.0.1:8000/api/state", timeout=8))["nodes"]
            rows.append({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "t": t,
                         **{f"{k}_n{i}": x[k] for i, x in enumerate(nodes, 1) for k in ("n", "rssi", "var")}})
            time.sleep(1)
        pd.DataFrame(rows).to_csv(path, index=False)
    d = pd.read_csv(path)
    fig, axes = plt.subplots(3, 1, figsize=(15, 11), dpi=150, sharex=True)
    fig.suptitle(f"Live readings, the lab, all 3 nodes ({d.time.iloc[0]} to {d.time.iloc[-1][-8:]})", fontsize=18, weight="bold", color=INK)
    for ax, col, title in ((axes[0], "n", "Frames per second"), (axes[1], "rssi", "Signal strength, RSSI (dBm)"),
                           (axes[2], "var", "CSI variance")):
        for i, name, c in ((1, "node 1 (S3 master)", BLUE), (2, "node 2 (slave)", "#ea580c"), (3, "node 3 (slave)", GREEN)):
            ax.plot(d.t, d[f"{col}_n{i}"], color=c, lw=1.4, label=name)
        ax.set_title(title, fontsize=12); ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_ylim(0, 30); axes[0].legend(frameon=False, ncol=3, loc="upper right"); axes[2].set_xlabel("seconds")
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(OUT / "06_live_3_nodes.png"); plt.close(fig)
    print(d[[c for c in d.columns if c[0] in "nr" and "_n" in c]].mean().round(1).to_dict())


if __name__ == "__main__":
    architecture(); fusion(); data_format(); recorded(); accuracy(); live()
