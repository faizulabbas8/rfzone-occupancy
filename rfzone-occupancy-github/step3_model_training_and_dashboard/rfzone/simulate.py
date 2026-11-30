"""Physics-based CSI simulator (for testing the pipeline without hardware).

Channel model (per node link AP -> node, 52 OFDM subcarriers at 2.437 GHz):
    H_k(t) = direct_k * shadow(t) + sum_i a_i (1+eps_i(t)) e^{-j2pi f_k L_i/c}   (static multipath + slow drift)
           + sum_p rho (d_los/(d1+d2))^1.5 e^{-j2pi f_k (d1+d2)/c}                (one reflector per person)
Seated people fidget, breathe (mm-scale) and occasionally shift posture; walking people
cross the room.  Per packet we add AGC jitter, thermal noise, interference bursts,
packet loss, then quantise to int8 exactly like the ESP32 CSI buffer.

This validates plumbing and gives order-of-magnitude behaviour.  It does NOT
tell you the accuracy you will get in your lab - only real data does.

CLI:
    python -m rfzone.simulate dataset --out data/sessions
    python -m rfzone.simulate live --host 127.0.0.1 --port 5005
"""
from __future__ import annotations
import argparse
import json
import socket
import time
import urllib.request
import zlib
from pathlib import Path
import numpy as np

from . import config as cfgmod, protocol
from .recorder import SessionWriter

C = 3e8
FC = 2.437e9
DF = (protocol.VALID_SC - 32) * 312.5e3
FREQ = FC + DF


class Env:
    """Session-level environment shared by all rooms (drift phase, furniture changes)."""

    def __init__(self, seed: int):
        r = np.random.default_rng(seed)
        self.seed = seed
        self.drift_phase = r.uniform(0, 2 * np.pi)
        self.drift_period = r.uniform(400, 900)


class _Person:
    pass


class RoomSim:
    def __init__(self, room, nodes, env: Env, seed: int, pps: float = 50.0, loss: float = 0.04):
        self.room, self.nodes, self.env, self.pps, self.loss = room, nodes, env, pps, loss
        self.rng = np.random.default_rng(seed)
        self.people: list[_Person] = []
        self.mode = "sit"
        self.ap = np.array(room.ap, float)
        self.seq = {n.id: 0 for n in nodes}
        self.links = {}
        for n in nodes:
            struct_rng = np.random.default_rng(zlib.crc32(f"{room.id}:{n.id}".encode()))
            sess_rng = np.random.default_rng([env.seed, n.id, 77])
            npth = 9
            L = struct_rng.uniform(0.8, 14, npth)
            a = struct_rng.uniform(0.05, 0.45, npth) * np.exp(-L / 9)
            a = a * (1 + 0.12 * sess_rng.standard_normal(npth))       # furniture moved a bit
            pos = np.array(n.pos, float)
            dlos = float(np.linalg.norm(pos - self.ap))
            ph = struct_rng.uniform(0, 2 * np.pi, npth)
            stat = np.exp(-2j * np.pi * np.multiply.outer(dlos + L, FREQ) / C) * np.exp(1j * ph)[:, None]
            direct = np.exp(-2j * np.pi * dlos * FREQ / C)
            h0 = direct + (a[:, None] * stat).sum(0)
            self.links[n.id] = dict(pos=pos, dlos=dlos, a=a, stat=stat, direct=direct,
                                    eps_phase=struct_rng.uniform(0, 2 * np.pi, npth),
                                    scale=35.0 / np.abs(h0).mean(), h0rms=np.abs(h0).mean(),
                                    snr=float(sess_rng.uniform(22, 29)),
                                    clock=int(sess_rng.integers(0, 2**40)))

    # ---- people ----------------------------------------------------------------------
    def set_people(self, n: int, mode: str = "sit"):
        self.mode = mode
        seats = [np.array(s, float) for s in self.room.seats]
        self.rng.shuffle(seats)
        w, d = self.room.size
        self.people = []
        for i in range(n):
            p = _Person()
            p.seat = seats[i].copy() if i < len(seats) else self.rng.uniform([0.5, 0.5], [w - 0.5, d - 0.5])
            walker = mode == "walk" or (mode == "mixed" and self.rng.random() < 0.3)
            p.kind = "walk" if walker else "sit"
            p.pos = p.seat.copy(); p.cur = p.seat.copy()
            p.target = p.pos.copy(); p.pause = 0.0
            p.speed = self.rng.uniform(0.6, 1.2)
            p.bf = self.rng.uniform(0.2, 0.33); p.bph = self.rng.uniform(0, 6.28)
            p.rho = self.rng.uniform(0.9, 1.15) * 0.14
            p.rph = self.rng.uniform(0, 6.28)
            self.people.append(p)

    def _step(self, dt: float):
        w, d = self.room.size
        for p in self.people:
            if p.kind == "sit":
                if self.rng.random() < dt / (12 if self.mode == "mixed" else 25):
                    p.cur = p.seat + self.rng.normal(0, 0.07, 2)        # posture shift
                p.pos = p.pos - 0.5 * (p.pos - p.cur) * dt + 0.004 * np.sqrt(dt / 0.1) * self.rng.standard_normal(2)
            else:
                if p.pause > 0:
                    p.pause -= dt
                    continue
                v = p.target - p.pos
                dist = np.linalg.norm(v)
                if dist < 0.15:
                    p.pause = self.rng.uniform(0, 3)
                    p.target = self.rng.uniform([0.4, 0.4], [w - 0.4, d - 0.4])
                else:
                    p.pos = p.pos + v / dist * p.speed * dt

    # ---- signal ----------------------------------------------------------------------
    def advance(self, t0: float, dur: float) -> dict:
        """Generate packets for [t0, t0+dur). -> {node_id: [(t, datagram), ...]}"""
        r = self.rng
        n_nom = int(dur * self.pps)
        tn = t0 + (np.arange(n_nom) + r.uniform(-0.15, 0.15, n_nom)) / self.pps
        # random loss, plus occasional half-second outages
        keep = r.random(n_nom) > self.loss
        if r.random() < dur / 120:
            s = r.integers(0, max(1, n_nom)); keep[s:s + int(0.5 * self.pps)] = False
        t = tn[keep]
        seq0 = {nid: self.seq[nid] + np.flatnonzero(keep) for nid in self.seq}
        for nid in self.seq:
            self.seq[nid] += n_nom
        P = len(self.people)
        if P:
            ticks = np.arange(t0, t0 + dur + 0.1, 0.1)
            traj = np.empty((len(ticks), P, 2))
            for i in range(len(ticks)):
                self._step(0.1)
                traj[i] = [p.pos for p in self.people]
            pos = np.stack([[np.interp(t, ticks, traj[:, j, c]) for c in range(2)] for j in range(P)], 0)  # (P,2,T)
            pos = pos.transpose(2, 0, 1)                                                                    # (T,P,2)
            sit = np.array([p.kind == "sit" for p in self.people])
            bf = np.array([p.bf for p in self.people]); bph = np.array([p.bph for p in self.people])
            breath = 0.003 * np.sin(2 * np.pi * np.outer(t, bf) + bph) * sit                              # (T,P)
            pos = pos + breath[:, :, None]
            rho = np.array([p.rho for p in self.people]); rph = np.array([p.rph for p in self.people])
        out = {}
        for n in self.nodes:
            lk = self.links[n.id]
            ep = 0.04 * np.sin(2 * np.pi * t[:, None] / self.env.drift_period + self.env.drift_phase
                               + 0.5 * lk["eps_phase"][None, :])                                          # (T,paths)
            H = ((1 + ep) * lk["a"]) @ lk["stat"]
            direct = np.tile(lk["direct"], (len(t), 1))
            if P:
                d1 = np.linalg.norm(pos - self.ap, axis=2); d2 = np.linalg.norm(pos - lk["pos"], axis=2)
                amp = rho * (lk["dlos"] / np.maximum(d1 + d2, lk["dlos"] + 0.2)) ** 1.5
                ph = np.exp(-2j * np.pi * (d1 + d2)[:, :, None] * FREQ / C) * np.exp(1j * rph)[None, :, None]
                H = H + (amp[:, :, None] * ph).sum(1)
                # shadowing: distance of each person to the AP->node line of sight
                ab = lk["pos"] - self.ap
                u = np.clip(((pos - self.ap) @ ab) / (ab @ ab), 0, 1)
                dline = np.linalg.norm(pos - (self.ap + u[:, :, None] * ab), axis=2)
                sh = (0.35 * np.exp(-(dline / 0.25) ** 2)).sum(1)
                direct = direct * np.maximum(0.3, 1 - sh)[:, None]
            H = (H + direct) * lk["scale"]
            T = len(t)
            gain = 10 ** (r.normal(0, 0.8, T) / 20) * np.exp(1j * r.uniform(0, 6.28, T))
            sigma = lk["h0rms"] * lk["scale"] * 10 ** (-lk["snr"] / 20) / np.sqrt(2)
            sig = sigma * np.where(r.random(T) < 0.008, 8.0, 1.0)
            H = H * gain[:, None] + sig[:, None] * (r.standard_normal(H.shape) + 1j * r.standard_normal(H.shape))
            raw = np.zeros((T, 128), np.int8)
            raw[:, 2 * protocol.VALID_SC] = np.clip(np.round(H.imag), -127, 127)
            raw[:, 2 * protocol.VALID_SC + 1] = np.clip(np.round(H.real), -127, 127)
            rssi = np.round(-48 - 10 * np.log10(lk["dlos"] / 3) + 20 * np.log10(np.abs(H).mean(1) / (lk["h0rms"] * lk["scale"]))
                            + r.normal(0, 0.7, T)).astype(int)
            out[n.id] = [(float(t[i]), protocol.pack(n.id, int(seq0[n.id][i]), int(t[i] * 1e6) + lk["clock"],
                                                      int(rssi[i]), -95, 6, 1, raw[i].tobytes()))
                         for i in range(T)]
        return out


def make_sims(cfg, env: Env, seed: int, pps: float):
    return {rid: RoomSim(r, cfg.room_nodes(rid), env, seed + i * 101, pps)
            for i, (rid, r) in enumerate(cfg.rooms.items())}


# ------------------------------------------------------------------------------------
def gen_dataset(cfg, out_dir, sessions=3, seg_s=90, counts=None, activities=("sit", "walk", "mixed"),
                seed=1, t_start=1_760_000_000.0, only_rooms=None, verbose=True):
    """Write simulated sessions (raw packets + labels) in the recorder's format."""
    out_dir = Path(out_dir)
    rng = np.random.default_rng(seed)
    for s in range(sessions):
        env = Env(seed * 1000 + s)
        sims = make_sims(cfg, env, seed * 7919 + s * 13, cfg.expected_pps)
        w = SessionWriter(out_dir, f"sim_s{seed}_{s}")
        t = t_start + s * 86400.0
        plan = []
        for c in (counts if counts is not None else range(0, cfg.rooms["lab"].count_cap + 1)):
            for a in (["empty"] if c == 0 else activities):
                plan.append((c, a))
                if c == 0:
                    plan.append((c, "empty"))
        order = rng.permutation(len(plan))
        for k in order:
            c, a = plan[k]
            for rid, sim in sims.items():
                if only_rooms and rid not in only_rooms:
                    continue
                # empty space stays empty in the training data; lab follows the plan
                cnt = c if rid == "lab" else 0
                sim.set_people(cnt, "sit" if a == "empty" else a)
            t0 = t
            for ch in np.arange(0, seg_s, 10.0):
                for rid, sim in sims.items():
                    if only_rooms and rid not in only_rooms:
                        continue
                    for nid, pk in sim.advance(t0 + ch, min(10.0, seg_s - ch)).items():
                        for tt, dg in pk:
                            w.write(nid, tt, dg)
            for rid, sim in sims.items():
                if only_rooms and rid not in only_rooms:
                    continue
                cnt = c if rid == "lab" else 0
                w.add_segment(dict(session=w.session, room=rid, count=cnt,
                                   activity=a if rid == "lab" else "empty", note="sim", t0=t0 + 0.0, t1=t0 + seg_s))
            t += seg_s + 5
        w.close()
        if verbose:
            print(f"  session {w.session}: {len(plan)} segments")


def _post(url, body):
    try:
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2).read()
    except Exception:
        pass


def live(cfg, host, port, http, step_s, seed, pps, warmup=75.0, mqtt_host=None, mqtt_port=1883):
    """Stream real-time simulated packets to a running gateway following a scenario."""
    env = Env(seed)
    sims = make_sims(cfg, env, seed * 31, pps)
    lab_plan = [(0, "sit"), (1, "sit"), (3, "sit"), (5, "mixed"), (8, "mixed"), (4, "walk"), (2, "sit"), (0, "sit")]
    emp_plan = [(0, "sit")] * 3 + [(1, "walk")] + [(0, "sit")] * 4
    if mqtt_host:
        import paho.mqtt.client as mq
        pub = mq.Client(mq.CallbackAPIVersion.VERSION2)
        pub.connect(mqtt_host, mqtt_port, keepalive=30); pub.loop_start()
        send = lambda dg: pub.publish(f"rfzone/csi/{dg[3]}", dg, qos=0)   # dg[3] = node id
        print(f"publishing simulated CSI to MQTT {mqtt_host}:{mqtt_port} topic rfzone/csi/<node>")
    else:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        send = lambda dg: sock.sendto(dg, (host, port))
    mono0, sim_t0 = time.monotonic(), time.time()
    step = 0
    next_change = 0.0
    print("streaming simulated CSI (Ctrl-C to stop)")
    t = sim_t0
    while True:
        elapsed = t - sim_t0
        if elapsed >= next_change:
            lc, lm = lab_plan[step % len(lab_plan)]
            ec, em = emp_plan[step % len(emp_plan)]
            if "lab" in sims:
                sims["lab"].set_people(lc, lm); _post(f"http://{host}:{http}/api/truth", {"room": "lab", "count": lc})
            if "empty_space" in sims:
                sims["empty_space"].set_people(ec, em); _post(f"http://{host}:{http}/api/truth", {"room": "empty_space", "count": ec})
            print(f"  t+{elapsed:5.0f}s  lab={lc} ({lm})  empty_space={ec}")
            step += 1; next_change += warmup if step == 1 else step_s
        pkts = []
        for sim in sims.values():
            for nid, pk in sim.advance(t, 1.0).items():
                pkts += pk
        pkts.sort(key=lambda x: x[0])
        for tt, dg in pkts:
            delay = (tt - sim_t0) - (time.monotonic() - mono0)
            if delay > 0:
                time.sleep(delay)
            send(dg)
        t += 1.0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dataset"); d.add_argument("--config", default="config/rooms.yaml")
    d.add_argument("--out", default="data/sessions"); d.add_argument("--sessions", type=int, default=3)
    d.add_argument("--seg", type=float, default=90); d.add_argument("--seed", type=int, default=1)
    l = sub.add_parser("live"); l.add_argument("--config", default="config/rooms.yaml")
    l.add_argument("--host", default="127.0.0.1"); l.add_argument("--port", type=int, default=5005)
    l.add_argument("--http", type=int, default=8000); l.add_argument("--step", type=float, default=60)
    l.add_argument("--seed", type=int, default=999)
    l.add_argument("--mqtt-host", default=None, help="publish to this MQTT broker instead of UDP")
    l.add_argument("--mqtt-port", type=int, default=1883)
    l.add_argument("--warmup", type=float, default=75, help="initial empty period (s), use it to calibrate")
    a = ap.parse_args()
    cfg = cfgmod.load(a.config)
    if a.cmd == "dataset":
        gen_dataset(cfg, a.out, a.sessions, a.seg, seed=a.seed)
    else:
        live(cfg, a.host, a.port, a.http, a.step, a.seed, cfg.expected_pps, a.warmup, a.mqtt_host, a.mqtt_port)
