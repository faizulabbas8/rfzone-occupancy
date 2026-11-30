"""Load rooms.yaml into small dataclasses."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import yaml


@dataclass
class NodeCfg:
    id: int
    name: str
    room: str
    pos: tuple[float, float]


@dataclass
class RoomCfg:
    id: str
    name: str
    capacity: int
    count_cap: int
    full_fraction: float
    features_from: list[int]
    size: tuple[float, float]
    ap: tuple[float, float]
    seats: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class Config:
    udp_port: int
    http_port: int
    window_s: float
    stride_s: float
    expected_pps: float
    nodes: dict[int, NodeCfg]
    rooms: dict[str, RoomCfg]
    mqtt: dict = field(default_factory=dict)

    def room_nodes(self, room_id: str) -> list[NodeCfg]:
        return [n for n in self.nodes.values() if n.room == room_id]


def load(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text())
    nodes = {int(k): NodeCfg(int(k), v["name"], v["room"], tuple(v.get("pos", (0, 0))))
             for k, v in raw["nodes"].items()}
    rooms = {}
    for rid, r in raw["rooms"].items():
        own = [n.id for n in nodes.values() if n.room == rid]
        rooms[rid] = RoomCfg(
            id=rid, name=r.get("name", rid), capacity=int(r["capacity"]),
            count_cap=int(r.get("count_cap", r["capacity"])),
            full_fraction=float(r.get("full_fraction", 0.75)),
            features_from=[int(x) for x in r.get("features_from", own)],
            size=tuple(r.get("size", (8, 6))), ap=tuple(r.get("ap", (0.3, 3.0))),
            seats=[tuple(s) for s in r.get("seats", [])])
    g, s = raw.get("gateway", {}), raw.get("signal", {})
    return Config(int(g.get("udp_port", 5005)), int(g.get("http_port", 8000)),
                  float(s.get("window_s", 10)), float(s.get("stride_s", 2)),
                  float(s.get("expected_pps", 50)), nodes, rooms, dict(g.get("mqtt") or {}))
