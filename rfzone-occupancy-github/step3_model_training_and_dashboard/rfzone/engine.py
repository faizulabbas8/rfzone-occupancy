"""Live inference engine: per-node buffers -> windows -> features -> smoothed room state."""
from __future__ import annotations
import csv
import json
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import numpy as np

from . import features, model
from .config import Config, RoomCfg


class NodeState:
    def __init__(self, cfg, maxlen):
        self.cfg = cfg
        self.buf = deque(maxlen=maxlen)       # (recv_ts, rssi, amp[52])
        self.rx = deque(maxlen=400)
        self.last_seen = 0.0
        self.rssi = None
        self.total = 0
        self.lost = 0
        self.last_seq = None
        self.acc = None; self.acc_n = 0; self.mot_sum = 0.0; self.prev_an = None
        self.base = None
        self.motion_hist = deque(maxlen=240)  # 2 min at 2 Hz
        self.col_hist = deque(maxlen=240)


@dataclass
class RoomRuntime:
    cfg: RoomCfg
    bundle: object | None = None
    calib: np.ndarray | None = None
    calib_ts: float | None = None
    ema_p: np.ndarray | None = None
    ema_est: float | None = None
    shown: int | None = None
    cand: int | None = None
    streak: int = 0
    present_hist: deque = field(default_factory=lambda: deque(maxlen=5))
    history: deque = field(default_factory=lambda: deque(maxlen=1800))
    truth: int | None = None
    calib_buf: list | None = None
    calib_names: list | None = None
    last_update: float = 0.0
    pub: dict = field(default_factory=dict)


class Engine:
    EMA = 0.35

    def __init__(self, cfg: Config, models_dir="models", log_dir: str | None = "logs"):
        self.cfg = cfg
        self.models_dir = Path(models_dir)
        pps = cfg.expected_pps
        self.nodes = {nid: NodeState(n, int(cfg.window_s * pps * 2.5)) for nid, n in cfg.nodes.items()}
        self.rooms = {rid: RoomRuntime(r) for rid, r in cfg.rooms.items()}
        self.min_pkts = int(0.4 * pps * cfg.window_s)
        self.unknown = 0
        self.started = time.time()
        self._log = None
        if log_dir:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            f = open(Path(log_dir) / f"predictions_{time.strftime('%Y%m%d')}.csv", "a", newline="")
            self._log = (f, csv.writer(f))
        self.load_models()

    # ---- models -----------------------------------------------------------------------
    def load_models(self):
        for rid, rt in self.rooms.items():
            clf, base = self.models_dir / f"{rid}.joblib", self.models_dir / f"{rid}_baseline.joblib"
            rt.bundle = model.load(clf) if clf.exists() else (model.load(base) if base.exists() else None)
            rt.calib, rt.calib_ts = None, None
            cf = self.models_dir / f"{rid}_calib.npz"
            if cf.exists() and rt.bundle is not None:
                z = np.load(cf, allow_pickle=False)
                if json.loads(str(z["names"])) == rt.bundle.names:
                    rt.calib, rt.calib_ts = z["vec"], float(z["ts"])
            rt.ema_p = rt.ema_est = rt.shown = rt.cand = None
            rt.streak = 0
            rt.present_hist.clear()

    def model_info(self):
        out = {}
        for rid, rt in self.rooms.items():
            out[rid] = rt.bundle.info() if rt.bundle else None
            if out[rid]:
                out[rid]["calibrated_at"] = rt.calib_ts
        return out

    # ---- ingest -----------------------------------------------------------------------
    def ingest(self, node_id, seq, rssi, amp, now=None):
        now = time.time() if now is None else now
        ns = self.nodes.get(node_id)
        if ns is None:
            self.unknown += 1
            return
        ns.buf.append((now, float(rssi), amp)); ns.rx.append(now)
        ns.last_seen, ns.rssi = now, rssi
        if ns.last_seq is not None:
            gap = (seq - ns.last_seq) & 0xFFFFFFFF
            if 1 < gap < 1000:
                ns.lost += gap - 1
        ns.last_seq = seq; ns.total += 1
        an = amp / (amp.mean() + 1e-6)
        if ns.prev_an is not None:
            ns.mot_sum += float(np.abs(an - ns.prev_an).mean())
        ns.prev_an = an
        ns.acc = an.copy() if ns.acc is None else ns.acc + an
        ns.acc_n += 1

    def _window(self, nid, now):
        cut = now - self.cfg.window_s
        items = [x for x in self.nodes[nid].buf if x[0] >= cut]
        if len(items) < self.min_pkts:
            return None
        return (np.fromiter((x[0] for x in items), float, len(items)),
                np.fromiter((x[1] for x in items), float, len(items)),
                np.stack([x[2] for x in items]))

    # ---- signal monitor (2 Hz) ----------------------------------------------------------
    def signal_tick(self):
        out = {}
        for nid, ns in self.nodes.items():
            if ns.acc_n < 2:
                ns.motion_hist.append(None); ns.col_hist.append(None)
                out[nid] = {"motion": None, "col": None, "rssi": ns.rssi}
                ns.acc, ns.acc_n, ns.mot_sum = None, 0, 0.0
                continue
            col = ns.acc / ns.acc_n
            motion = ns.mot_sum / (ns.acc_n - 1)
            ns.base = col if ns.base is None else 0.97 * ns.base + 0.03 * col
            dev = [round(float(v), 3) for v in np.abs(col - ns.base)]
            ns.motion_hist.append(round(motion, 4)); ns.col_hist.append(dev)
            out[nid] = {"motion": round(motion, 4), "col": dev, "rssi": ns.rssi}
            ns.acc, ns.acc_n, ns.mot_sum = None, 0, 0.0
        return out

    # ---- predictions --------------------------------------------------------------------
    def tick(self, now=None):
        now = time.time() if now is None else now
        for rt in self.rooms.values():
            self._room_tick(rt, now)

    def _room_tick(self, rt: RoomRuntime, now: float):
        rc, b = rt.cfg, rt.bundle
        base_pub = dict(id=rc.id, name=rc.name, capacity=rc.capacity, truth=rt.truth, updated=now,
                        stale=False, missing=[], calibrated_at=rt.calib_ts)
        nodes = b.nodes if b is not None else rc.features_from
        wins, missing = {}, []
        for nid in nodes:
            w = self._window(nid, now)
            (wins.__setitem__(nid, w) if w is not None else missing.append(self.cfg.nodes[nid].name))
        rv = None if missing else features.room_vector(wins)
        if rv is not None and rt.calib_buf is not None:
            rt.calib_buf.append(rv[0]); rt.calib_names = rv[1]
        if b is None:
            rt.pub = {**base_pub, "mode": "uncalibrated", "state": "UNCALIBRATED", "count": None,
                      "missing": missing}
            return
        if rv is None or rv[1] != b.names:
            rt.pub = {**rt.pub, **base_pub, "stale": True, "missing": missing or ["window"],
                      "mode": b.kind}
            if now - rt.last_update > 30:
                rt.pub.update(state="OFFLINE", count=None)
            return
        x = rv[0]
        rt.last_update = now
        if b.kind == "classifier":
            base = rt.calib if rt.calib is not None else b.baseline_ref
            res = b.predict(x - base)
            a = self.EMA
            rt.ema_p = res["proba"] if rt.ema_p is None else a * res["proba"] + (1 - a) * rt.ema_p
            rt.ema_est = res["estimate"] if rt.ema_est is None else a * res["estimate"] + (1 - a) * rt.ema_est
            cls = np.asarray(b.classes)
            p0 = float(rt.ema_p[list(cls).index(0)]) if 0 in cls else 0.0
            cand = model.hybrid_count(p0, rt.ema_est, int(cls.max()))
            if rt.shown is None:
                rt.shown = cand
            elif cand != rt.shown:
                rt.streak = rt.streak + 1 if cand == rt.cand else 1
                rt.cand = cand
                if rt.streak >= 2:
                    rt.shown, rt.streak = cand, 0
            else:
                rt.streak = 0
            cdf = np.cumsum(rt.ema_p)
            lo, hi = int(cls[np.searchsorted(cdf, 0.10)]), int(cls[min(np.searchsorted(cdf, 0.90), len(cls) - 1)])
            lo, hi = (0, 0) if rt.shown == 0 else (min(lo, rt.shown), max(hi, rt.shown))
            conf = float(sum(pp for c, pp in zip(cls, rt.ema_p) if abs(c - rt.shown) <= 1))
            state = model.state_of(rt.shown, rc.capacity, rc.full_fraction)
            rt.pub = {**base_pub, "mode": "classifier", "state": state, "count": int(rt.shown),
                      "estimate": round(float(rt.ema_est), 2), "range": [lo, hi], "confidence": round(conf, 3),
                      "p_empty": round(p0, 3), "classes": [int(c) for c in cls],
                      "probs": [round(float(v), 3) for v in rt.ema_p],
                      "calibration": "today" if rt.calib is not None else "training-mean"}
        else:
            res = b.predict(x)
            rt.present_hist.append(res["score"] > res["thr"])
            present = sum(rt.present_hist) >= 2
            rt.pub = {**base_pub, "mode": "baseline", "state": "PRESENT" if present else "EMPTY",
                      "count": None, "score": round(res["score"], 2), "thr": round(res["thr"], 2),
                      "calibration": "today" if rt.calib_ts else "training"}
        p = rt.pub
        rt.history.append((now, p.get("count"), p.get("estimate"), rt.truth, p["state"]))
        if self._log:
            self._log[1].writerow([f"{now:.2f}", rc.id, p["state"], p.get("count"), p.get("estimate"),
                                   p.get("p_empty"), p.get("score"), rt.truth, p.get("calibration")])
            self._log[0].flush()

    # ---- same-day empty-room calibration ---------------------------------------------------
    def start_calibration(self, room_id: str):
        self.rooms[room_id].calib_buf = []

    def finish_calibration(self, room_id: str) -> int:
        """Median of the feature vectors seen during calibration becomes today's baseline."""
        rt = self.rooms[room_id]
        X = np.array(rt.calib_buf or [])
        names, rt.calib_buf = rt.calib_names, None
        if len(X) < 10:
            raise RuntimeError(f"only {len(X)} usable windows - are all nodes streaming?")
        self.models_dir.mkdir(exist_ok=True)
        np.savez(self.models_dir / f"{room_id}_calib.npz", vec=np.median(X, 0), names=json.dumps(names),
                 ts=time.time())
        if rt.bundle is None or rt.bundle.kind == "baseline":
            nodes = rt.bundle.nodes if rt.bundle else rt.cfg.features_from
            det = model.BaselineDetector(room_id, nodes, names, self.cfg.window_s).fit(X)
            model.save(det, self.models_dir / f"{room_id}_baseline.joblib")
        self.load_models()
        return len(X)

    # ---- views --------------------------------------------------------------------------
    def node_health(self, now=None):
        now = time.time() if now is None else now
        exp = self.cfg.expected_pps
        out = {}
        for nid, ns in self.nodes.items():
            pps = sum(1 for t in ns.rx if t > now - 5) / 5.0
            age = now - ns.last_seen if ns.last_seen else None
            status = "down" if (age is None or age > 3 or pps < 0.2 * exp) else ("warn" if pps < 0.6 * exp else "ok")
            tot = ns.total + ns.lost
            out[nid] = dict(name=ns.cfg.name, room=ns.cfg.room, pps=round(pps, 1), rssi=ns.rssi,
                            age=None if age is None else round(age, 1), status=status,
                            loss=round(100 * ns.lost / tot, 1) if tot else 0.0)
        return out

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        return {"rooms": {rid: rt.pub for rid, rt in self.rooms.items()},
                "nodes": self.node_health(now), "uptime": round(now - self.started)}

    def history(self, max_points=900):
        return {rid: [list(h) for h in list(rt.history)[-max_points:]] for rid, rt in self.rooms.items()}

    def signal_history(self):
        return {nid: {"motion": list(ns.motion_hist), "cols": list(ns.col_hist)} for nid, ns in self.nodes.items()}
