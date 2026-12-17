"""Запуск обробника: Adafruit IO (MQTT) <-> Processor <-> SQLite <-> HTTP API.

    export AIO_USERNAME=...  AIO_KEY=...     # секрети лише зі змінних середовища
    python main.py
"""
from __future__ import annotations

import json
import logging
import signal
import sys
import threading
import uuid

import paho.mqtt.client as mqtt

from api import make_server
from config import Config
from contract import unwrap_envelope
from processor import Processor
from store import Store

log = logging.getLogger("main")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    cfg = Config.from_env()
    if not cfg.aio_username or not cfg.aio_key:
        log.error("Задайте AIO_USERNAME і AIO_KEY у змінних середовища (див. README).")
        return 2

    store = Store(cfg.db_path)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"archive-processor-{uuid.uuid4().hex[:6]}")
    client.username_pw_set(cfg.aio_username, cfg.aio_key)
    if cfg.mqtt_port == 8883:
        client.tls_set()  # перевірка сертифіката сервера системними CA
    client.reconnect_delay_set(min_delay=1, max_delay=60)

    def publish(topic: str, payload: str) -> bool:
        # Не ставимо повідомлення в чергу paho під час розриву: команда має сенс лише зараз,
        # інакше статус «sent» був би неправдивим.
        if not client.is_connected():
            return False
        # Конверт Adafruit IO: зберігається і доставляється лише значення "value" (див. firmware/sketch.ino)
        envelope = json.dumps({"value": payload})
        return client.publish(topic, envelope, qos=1).rc == mqtt.MQTT_ERR_SUCCESS

    proc = Processor(cfg, store, publish)

    def on_connect(c, _ud, _flags, reason_code, _props):
        if reason_code.is_failure:
            log.error("MQTT: підключення відхилено: %s", reason_code)
            return
        log.info("MQTT підключено до %s:%s", cfg.mqtt_host, cfg.mqtt_port)
        c.subscribe([(cfg.topic_telemetry, 1), (cfg.topic_ack, 1)])

    def on_disconnect(_c, _ud, _flags, reason_code, _props):
        log.warning("MQTT: розрив зв'язку (%s), буде автоматичне перепідключення", reason_code)

    def on_message(_c, _ud, msg):
        try:
            payload = unwrap_envelope(msg.payload)
            if msg.topic == cfg.topic_telemetry:
                proc.handle_telemetry(payload)
            elif msg.topic == cfg.topic_ack:
                proc.handle_ack(payload)
        except Exception:  # noqa: BLE001 - одна погана подія не повинна зупиняти сервіс
            log.exception("помилка обробки %s", msg.topic)

    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message

    stop = threading.Event()

    def ticker():
        while not stop.wait(5.0):
            try:
                proc.tick()
            except Exception:  # noqa: BLE001
                log.exception("помилка tick")

    threading.Thread(target=ticker, daemon=True).start()
    api = make_server(proc, cfg.api_host, cfg.api_port)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    log.info("API/панель: http://%s:%s/", cfg.api_host, cfg.api_port)

    def shutdown(*_):
        stop.set()
        client.disconnect()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    client.connect_async(cfg.mqtt_host, cfg.mqtt_port, keepalive=60)
    client.loop_forever(retry_first_connection=True)
    api.shutdown()
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
