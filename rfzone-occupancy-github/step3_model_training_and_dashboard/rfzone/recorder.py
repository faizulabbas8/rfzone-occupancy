"""Raw packet recorder + label segments.

Session layout (also written by the simulator, read by the trainer):
    data/sessions/<session>/node_<id>.bin   records of [recv_ts f64][len u16][datagram]
    data/sessions/<session>/segments.jsonl  one JSON line per labelled segment
"""
from __future__ import annotations
import json
import struct
import time
from pathlib import Path

REC = struct.Struct("<dH")


class SessionWriter:
    def __init__(self, root: Path, session: str):
        self.dir = Path(root) / session
        self.dir.mkdir(parents=True, exist_ok=True)
        self.session = session
        self._fh: dict[int, object] = {}

    def write(self, node_id: int, recv_ts: float, datagram: bytes):
        fh = self._fh.get(node_id)
        if fh is None:
            fh = self._fh[node_id] = open(self.dir / f"node_{node_id}.bin", "ab")
        fh.write(REC.pack(recv_ts, len(datagram)) + datagram)

    def add_segment(self, seg: dict):
        with open(self.dir / "segments.jsonl", "a") as f:
            f.write(json.dumps(seg) + "\n")

    def flush(self):
        for fh in self._fh.values():
            fh.flush()

    def close(self):
        for fh in self._fh.values():
            fh.close()
        self._fh.clear()


class Recorder:
    """Live recorder driven by the dashboard. One open segment per room."""

    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir)
        self.writer: SessionWriter | None = None
        self.active: dict[str, dict] = {}

    def start(self, room: str, count: int, activity: str, note: str = "",
              session: str | None = None, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        session = session or time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        if room in self.active:
            self.stop(room, now)
        if self.writer is None or self.writer.session != session:
            if self.active:  # different session requested while others are running
                raise ValueError("stop the other recording first or reuse its session name")
            if self.writer:
                self.writer.close()
            self.writer = SessionWriter(self.root, session)
        seg = dict(session=session, room=room, count=int(count), activity=activity,
                   note=note, t0=now, t1=None)
        self.active[room] = seg
        return seg

    def stop(self, room: str, now: float | None = None) -> dict | None:
        seg = self.active.pop(room, None)
        if seg and self.writer:
            seg["t1"] = time.time() if now is None else now
            self.writer.add_segment(seg)
            self.writer.flush()
        if not self.active and self.writer:
            self.writer.close()
        return seg

    def stop_all(self):
        for r in list(self.active):
            self.stop(r)

    def write(self, node_id: int, recv_ts: float, datagram: bytes):
        if self.active and self.writer:
            self.writer.write(node_id, recv_ts, datagram)

    def status(self) -> dict:
        return {"session": self.writer.session if self.writer else None,
                "active": {r: {"count": s["count"], "activity": s["activity"], "t0": s["t0"]}
                           for r, s in self.active.items()}}
