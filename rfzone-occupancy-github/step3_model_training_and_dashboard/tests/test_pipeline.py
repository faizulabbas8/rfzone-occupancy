"""End-to-end tests on simulated data (no hardware needed).  Run:  pytest -q tests"""
import json
import numpy as np
import pytest
from fastapi.testclient import TestClient

from rfzone import config, dataset, features, model, protocol, simulate
from rfzone.engine import Engine
from rfzone.recorder import Recorder
from rfzone.server import create_app

CFG = "config/rooms.yaml"


def test_protocol_roundtrip():
    raw = np.random.default_rng(0).integers(-100, 100, 128).astype(np.int8).tobytes()
    dg = protocol.pack(3, 70000, 123456789, -55, -95, 6, 1, raw)
    assert protocol.HDR_SIZE == 22 and len(dg) == 22 + 128
    node, seq, ts, rssi, noise, ch, flags, amp = protocol.decode(dg)
    assert (node, seq, ts, rssi, noise, ch, flags) == (3, 70000, 123456789, -55, -95, 6, 1)
    assert amp.shape == (52,) and np.all(amp >= 0)
    assert protocol.decode(b"garbage" * 30) is None
    assert protocol.decode(dg[:50]) is None


def test_features_shape_and_gain_invariance():
    cfg = config.load(CFG)
    sim = simulate.make_sims(cfg, simulate.Env(1), 5, 50)["lab"]
    sim.set_people(3, "walk")
    pk = sim.advance(1e9, 10)[1]
    t = np.array([p[0] for p in pk]); d = [protocol.decode(p[1]) for p in pk]
    r = np.array([x[3] for x in d], float); a = np.array([x[7] for x in d])
    f1 = features.node_features(t, r, a)
    f2 = features.node_features(t, r, a * 3.0)          # AGC-like global gain change
    assert f1.shape == (len(features.NAMES),) and np.all(np.isfinite(f1))
    static = [i for i, n in enumerate(features.NAMES) if n.startswith(("static", "std", "mi_", "bp_rel"))]
    assert np.allclose(f1[static], f2[static], atol=1e-2)
    assert features.node_features(t[:10], r[:10], a[:10]) is None


def test_recorder_segments(tmp_path):
    rec = Recorder(tmp_path)
    rec.start("lab", 2, "sit", session="s1", now=100.0)
    rec.write(1, 100.5, b"x")
    seg = rec.stop("lab", now=130.0)
    assert seg["t1"] == 130.0
    assert (tmp_path / "s1" / "segments.jsonl").exists()
    assert len(dataset.load_segments(tmp_path / "s1")) == 1


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    root = tmp_path_factory.mktemp("rz")
    cfg = config.load(CFG)
    simulate.gen_dataset(cfg, root / "sessions", sessions=3, seg_s=45, counts=[0, 1, 3, 5, 8],
                         activities=("sit", "mixed"), seed=11, verbose=False)
    from rfzone import train
    train.main(["--config", CFG, "--data", str(root / "sessions"), "--room", "lab", "--out", str(root / "models")])
    train.main(["--config", CFG, "--data", str(root / "sessions"), "--room", "empty_space", "--out", str(root / "models")])
    return root


def test_training_reports_honest_cv(trained):
    rep = json.loads((trained / "models" / "lab_report.json").read_text())
    assert rep["presence_f1"] > 0.95          # empty vs occupied must be solid on unseen sessions
    assert rep["empty_specificity"] > 0.85
    assert rep["within1"] > 0.45
    assert (trained / "models" / "lab.joblib").exists()
    assert (trained / "models" / "empty_space_baseline.joblib").exists()


def test_live_engine_with_calibration(trained):
    cfg = config.load(CFG)
    eng = Engine(cfg, trained / "models", log_dir=None)
    sims = simulate.make_sims(cfg, simulate.Env(31337), 4, 50)
    t = [2e9]

    def run(sec):
        for _ in range(sec):
            for sim in sims.values():
                for nid, pk in sim.advance(t[0], 1.0).items():
                    for tt, dg in pk:
                        d = protocol.decode(dg); eng.ingest(nid, d[1], d[3], d[7], now=tt)
            t[0] += 1
            if int(t[0]) % 2 == 0:
                eng.tick(now=t[0])
    for s in sims.values():
        s.set_people(0, "sit")
    eng.start_calibration("lab"); run(150)
    assert eng.finish_calibration("lab") >= 40
    out = {}
    for n in (0, 8, 0):
        sims["lab"].set_people(n, "mixed"); run(50)
        out.setdefault(n, []).append(eng.rooms["lab"].pub)
    assert out[0][0]["state"] == "EMPTY" and out[0][1]["state"] == "EMPTY"
    assert out[8][0]["state"] in ("PARTIAL", "FULL") and out[8][0]["count"] >= 4
    assert out[8][0]["calibration"] == "today"


def test_http_and_websocket(trained, tmp_path):
    app = create_app(CFG, str(tmp_path / "s"), str(trained / "models"), log_dir=None, udp_port=0)
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        st = c.get("/api/status").json()
        assert set(st["rooms"]) == {"lab", "empty_space"}
        r = c.post("/api/record/start", json={"room": "lab", "count": 2, "activity": "sit", "session": "t1"})
        assert r.status_code == 200
        assert c.post("/api/calibrate", json={"room": "lab", "minutes": 1}).status_code == 409
        assert c.post("/api/record/stop", json={"room": "lab"}).json()["t1"] is not None
        assert c.post("/api/record/start", json={"room": "nope", "count": 1}).status_code == 404
        with c.websocket_connect("/ws") as ws:
            hello = json.loads(ws.receive_text())
            assert hello["type"] == "hello" and "lab" in hello["rooms"]


def test_mqtt_ingest_path(tmp_path):
    """Publish simulated packets to a real (in-process) MQTT broker; the gateway must ingest them."""
    pytest.importorskip("amqtt")
    import asyncio, socket, threading, time
    import paho.mqtt.client as mq
    from amqtt.broker import Broker
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    cfgb = {"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}}, "sys_interval": 0,
            "auth": {"allow-anonymous": True, "plugins": ["auth_anonymous"]}, "topic-check": {"enabled": False}}
    box = {}

    def run():
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop); box["loop"] = loop
        b = Broker(cfgb, loop=loop); box["b"] = b
        loop.run_until_complete(b.start()); box["up"] = True; loop.run_forever()
    threading.Thread(target=run, daemon=True).start()
    for _ in range(50):
        if box.get("up"): break
        time.sleep(0.1)
    assert box.get("up")
    cfg = config.load(CFG)
    sim = simulate.make_sims(cfg, simulate.Env(5), 6, 50)["lab"]; sim.set_people(2, "sit")
    pk = sim.advance(1e9, 1.0)[1][:25]
    app = create_app(CFG, str(tmp_path / "s"), str(tmp_path / "m"), log_dir=None, udp_port=0,
                     mqtt={"host": "127.0.0.1", "port": port})
    with TestClient(app) as c:
        for _ in range(60):
            if c.get("/api/status").json()["transport"]["mqtt"]["connected"]: break
            time.sleep(0.1)
        assert c.get("/api/status").json()["transport"]["mqtt"]["connected"]
        pub = mq.Client(mq.CallbackAPIVersion.VERSION2); pub.connect("127.0.0.1", port); pub.loop_start()
        for _, dg in pk:
            pub.publish("rfzone/csi/1", dg, qos=0)
        ctx = app.state.ctx
        for _ in range(50):
            if ctx.engine.nodes[1].total >= len(pk): break
            time.sleep(0.1)
        assert ctx.engine.nodes[1].total == len(pk)
        assert c.get("/api/status").json()["transport"]["mqtt"]["messages"] == len(pk)
        pub.loop_stop()
