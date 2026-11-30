"""Gateway: UDP CSI ingest -> engine -> WebSocket dashboard, plus recording / calibration API.

    python -m rfzone.server --config config/rooms.yaml
"""
from __future__ import annotations
import argparse
import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config as cfgmod, model, protocol
from .engine import Engine
from .mqtt_in import MqttIngest
from .recorder import Recorder

DASH = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"


class RecStart(BaseModel):
    room: str
    count: int
    activity: str = "sit"
    note: str = ""
    session: str | None = None


class RoomReq(BaseModel):
    room: str


class CalibReq(BaseModel):
    room: str
    minutes: float = 3.0


class TruthReq(BaseModel):
    room: str
    count: int | None = None


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, ctx):
        self.ctx = ctx

    def datagram_received(self, data, addr):
        self.ctx.handle(data, time.time())


class Ctx:
    pass


def create_app(config_path="config/rooms.yaml", data_dir="data/sessions", models_dir="models",
               log_dir="logs", udp_port: int | None = None, mqtt: dict | None = None) -> FastAPI:
    cfg = cfgmod.load(config_path)
    ctx = Ctx()
    ctx.cfg, ctx.bad = cfg, 0
    ctx.engine = Engine(cfg, models_dir, log_dir)
    ctx.recorder = Recorder(data_dir)
    ctx.clients = set()
    ctx.calibrating = {}     # room -> {"until": ts, "total": s}
    ctx.data_dir, ctx.models_dir = data_dir, Path(models_dir)
    port = cfg.udp_port if udp_port is None else udp_port
    mqtt_cfg = {**cfg.mqtt, **(mqtt or {})}
    ctx.mqtt = None

    def handle(data: bytes, now: float):
        """One CSI datagram (from UDP or MQTT) -> engine + recorder."""
        d = protocol.decode(data)
        if d is None:
            ctx.bad += 1
            return
        node, seq, _ts, rssi, _n, _ch, _fl, amp = d
        ctx.engine.ingest(node, seq, rssi, amp, now)
        ctx.recorder.write(node, now, data)
    ctx.handle = handle

    async def broadcast(msg: dict):
        text = json.dumps(msg)
        dead = []
        for ws in list(ctx.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            ctx.clients.discard(ws)

    def status_blob():
        s = ctx.engine.snapshot()
        s.update(type="state", ts=time.time(), recording=ctx.recorder.status(),
                 calibrating=ctx.calibrating, bad_packets=ctx.bad, unknown_packets=ctx.engine.unknown,
                 transport={"udp_port": getattr(ctx, "udp_port", None),
                            "mqtt": ctx.mqtt.info() if ctx.mqtt else None})
        return s

    async def loops():
        n, next_pred = 0, time.time() + cfg.stride_s
        while True:
            await asyncio.sleep(0.5)
            n += 1
            sig = ctx.engine.signal_tick()
            await broadcast({"type": "signal", "ts": time.time(), "nodes": sig})
            if time.time() >= next_pred:
                ctx.engine.tick(); next_pred += cfg.stride_s
            if n % 2 == 0:
                await broadcast(status_blob())

    @asynccontextmanager
    async def lifespan(app):
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(lambda: _Udp(ctx), local_addr=("0.0.0.0", port))
        ctx.udp_port = transport.get_extra_info("sockname")[1]
        if mqtt_cfg.get("host"):
            ctx.mqtt = MqttIngest(mqtt_cfg["host"], mqtt_cfg.get("port", 1883), mqtt_cfg.get("topic", "rfzone/csi/#"),
                                  mqtt_cfg.get("username", ""), mqtt_cfg.get("password", ""),
                                  on_data=lambda data, now: loop.call_soon_threadsafe(handle, data, now))
            ctx.mqtt.start()
        task = asyncio.create_task(loops())
        yield
        task.cancel()
        if ctx.mqtt:
            ctx.mqtt.stop()
        ctx.recorder.stop_all()
        transport.close()

    app = FastAPI(title="RF-Zone gateway", lifespan=lifespan)
    app.state.ctx = ctx

    @app.get("/")
    def index():
        return FileResponse(DASH)

    @app.get("/api/status")
    def status():
        return status_blob()

    @app.websocket("/ws")
    async def ws(ws: WebSocket):
        await ws.accept()
        ctx.clients.add(ws)
        hello = dict(
            type="hello", window_s=cfg.window_s, stride_s=cfg.stride_s, expected_pps=cfg.expected_pps,
            rooms={rid: dict(name=r.name, capacity=r.capacity, count_cap=r.count_cap, size=r.size, ap=r.ap,
                             seats=r.seats, features_from=r.features_from,
                             nodes=[n.id for n in cfg.room_nodes(rid)]) for rid, r in cfg.rooms.items()},
            nodes={nid: dict(name=n.name, room=n.room, pos=n.pos) for nid, n in cfg.nodes.items()},
            history=ctx.engine.history(), signal=ctx.engine.signal_history(),
            models=ctx.engine.model_info())
        try:
            await ws.send_text(json.dumps(hello))
            await ws.send_text(json.dumps(status_blob()))
            while True:
                await ws.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            ctx.clients.discard(ws)

    def _room(room):
        if room not in cfg.rooms:
            raise HTTPException(404, f"unknown room {room}")

    @app.post("/api/record/start")
    def rec_start(r: RecStart):
        _room(r.room)
        if r.room in ctx.calibrating:
            raise HTTPException(409, "calibration running for this room")
        try:
            seg = ctx.recorder.start(r.room, r.count, r.activity, r.note, r.session)
        except ValueError as e:
            raise HTTPException(409, str(e))
        ctx.engine.rooms[r.room].truth = r.count
        return seg

    @app.post("/api/record/stop")
    def rec_stop(r: RoomReq):
        _room(r.room)
        seg = ctx.recorder.stop(r.room)
        ctx.engine.rooms[r.room].truth = None
        return seg or {}

    @app.post("/api/truth")
    def truth(r: TruthReq):
        _room(r.room)
        ctx.engine.rooms[r.room].truth = r.count
        return {"ok": True}

    @app.get("/api/models")
    def models_info():
        return ctx.engine.model_info()

    @app.post("/api/models/reload")
    def reload():
        ctx.engine.load_models()
        return ctx.engine.model_info()

    async def _calibrate(room, seconds):
        try:
            await asyncio.sleep(seconds)
            ctx.recorder.stop(room)              # the raw data stays on disk as an empty-room training session
            ctx.engine.rooms[room].truth = None
            n = ctx.engine.finish_calibration(room)
            ctx.calibrating.pop(room, None)
            return n
        except asyncio.CancelledError:
            raise
        except Exception as e:  # surfaced on the dashboard
            ctx.engine.rooms[room].calib_buf = None
            ctx.calibrating[room] = {"error": str(e), "until": 0, "total": 0}

    @app.post("/api/calibrate")
    async def calibrate(r: CalibReq):
        _room(r.room)
        others = [x for x in ctx.recorder.active if x not in ctx.calibrating]
        if others or r.room in ctx.calibrating:
            raise HTTPException(409, "stop recordings / wait for the running calibration first")
        ctx.models_dir.mkdir(exist_ok=True)
        # rooms calibrated together share one session (same empty period)
        session = next((c["session"] for c in ctx.calibrating.values() if "session" in c),
                       "calib_" + time.strftime("%Y%m%d_%H%M%S"))
        ctx.recorder.start(r.room, 0, "empty", "calibration", session)
        ctx.engine.rooms[r.room].truth = 0
        ctx.engine.start_calibration(r.room)
        secs = max(60.0, r.minutes * 60)
        ctx.calibrating[r.room] = {"until": time.time() + secs, "total": secs, "session": session}
        asyncio.create_task(_calibrate(r.room, secs))
        return {"session": session, "seconds": secs}

    return app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/rooms.yaml")
    ap.add_argument("--data", default="data/sessions")
    ap.add_argument("--models", default="models")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--mqtt-host", help="receive CSI from this MQTT broker (overrides config)")
    ap.add_argument("--mqtt-port", type=int, default=None)
    ap.add_argument("--mqtt-topic", default=None)
    ap.add_argument("--mqtt-user", default=None)
    ap.add_argument("--mqtt-pass", default=None)
    a = ap.parse_args()
    import uvicorn
    cfg = cfgmod.load(a.config)
    over = {k: v for k, v in dict(host=a.mqtt_host, port=a.mqtt_port, topic=a.mqtt_topic,
                                  username=a.mqtt_user, password=a.mqtt_pass).items() if v is not None}
    app = create_app(a.config, a.data, a.models, mqtt=over or None)
    uvicorn.run(app, host=a.host, port=cfg.http_port, log_level="warning")


if __name__ == "__main__":
    main()
