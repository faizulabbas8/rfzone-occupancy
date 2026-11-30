"""MQTT subscriber: delivers raw CSI datagrams (same binary format as UDP) to a callback."""
from __future__ import annotations
import os
import time
import paho.mqtt.client as mqtt


class MqttIngest:
    def __init__(self, host, port=1883, topic="rfzone/csi/#", username="", password="", on_data=None):
        self.host, self.port, self.topic, self.on_data = host, int(port), topic, on_data
        self.connected = False
        self.messages = 0
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"rfzone-gw-{os.getpid()}")
        if username:
            self.c.username_pw_set(username, password)
        self.c.reconnect_delay_set(1, 10)
        self.c.on_connect = self._on_connect
        self.c.on_disconnect = self._on_disconnect
        self.c.on_message = self._on_message

    def start(self):
        self.c.connect_async(self.host, self.port, keepalive=30)
        self.c.loop_start()

    def stop(self):
        self.c.loop_stop()
        try:
            self.c.disconnect()
        except Exception:
            pass

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = not reason_code.is_failure
        if self.connected:
            client.subscribe(self.topic, qos=0)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = False

    def _on_message(self, client, userdata, msg):
        self.messages += 1
        if self.on_data:
            self.on_data(bytes(msg.payload), time.time())   # stamp arrival time here

    def info(self):
        return {"host": self.host, "port": self.port, "topic": self.topic,
                "connected": self.connected, "messages": self.messages}
