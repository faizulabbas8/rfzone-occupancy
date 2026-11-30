"""Tiny MQTT broker (pure Python, pip-installable, no admin rights needed).

    python scripts/broker.py [--bind 0.0.0.0] [--port 1883]

Anonymous access: fine on an isolated lab network.  For passwords/TLS use Mosquitto instead.
"""
import argparse
import asyncio
from amqtt.broker import Broker

ap = argparse.ArgumentParser()
ap.add_argument("--bind", default="0.0.0.0")
ap.add_argument("--port", type=int, default=1883)
a = ap.parse_args()
cfg = {"listeners": {"default": {"type": "tcp", "bind": f"{a.bind}:{a.port}"}},
       "sys_interval": 0,
       "auth": {"allow-anonymous": True, "plugins": ["auth_anonymous"]},
       "topic-check": {"enabled": False}}


async def main():
    b = Broker(cfg)
    await b.start()
    print(f"MQTT broker listening on {a.bind}:{a.port}  (Ctrl-C to stop)")
    await asyncio.Event().wait()

try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
