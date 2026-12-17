"""Конфігурація обробника. Секрети беруться лише зі змінних середовища."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    # --- Adafruit IO ---
    aio_username: str = ""
    aio_key: str = ""
    mqtt_host: str = "io.adafruit.com"
    mqtt_port: int = 8883  # TLS; 1883 — без шифрування

    # --- пристрій і фіди ---
    device_id: str = "archive-12"
    feed_telemetry: str = "archive-telemetry"
    feed_command: str = "archive-command"
    feed_ack: str = "archive-ack"

    # --- правило варіанта 12: >65 % 5 хв -> осушення; <55 % -> стоп ---
    high_rh: float = 65.0        # строго більше
    low_rh: float = 55.0         # строго менше
    hold_s: float = 300.0        # безперервне утримання вище high_rh
    stop_confirm: int = 2        # послідовних значень нижче low_rh для зняття
    max_gap_s: float = 45.0      # пропуск довший за це розриває вікно (період 10 с)

    # --- перевірка подій ---
    max_age_s: float = 120.0     # старіші події відхиляються
    max_future_s: float = 60.0   # події «з майбутнього» відхиляються
    max_payload_bytes: int = 1024

    # --- команди ---
    command_ttl_s: int = 30      # термін дії команди; без ACK -> unknown
    reconcile_margin_s: float = 20.0
    reconcile_min_interval_s: float = 60.0
    offline_after_s: float = 45.0  # немає телеметрії -> пристрій offline

    # --- сховище та API ---
    db_path: str = "archive.db"
    api_host: str = "127.0.0.1"
    api_port: int = 8080

    def topic(self, feed: str) -> str:
        return f"{self.aio_username}/feeds/{feed}"

    @property
    def topic_telemetry(self) -> str:
        return self.topic(self.feed_telemetry)

    @property
    def topic_command(self) -> str:
        return self.topic(self.feed_command)

    @property
    def topic_ack(self) -> str:
        return self.topic(self.feed_ack)

    @staticmethod
    def from_env() -> "Config":
        e = os.environ
        d = Config()
        return Config(
            aio_username=e.get("AIO_USERNAME", ""),
            aio_key=e.get("AIO_KEY", ""),
            mqtt_port=int(e.get("MQTT_PORT", d.mqtt_port)),
            device_id=e.get("DEVICE_ID", d.device_id),
            high_rh=float(e.get("HIGH_RH", d.high_rh)),
            low_rh=float(e.get("LOW_RH", d.low_rh)),
            hold_s=float(e.get("HOLD_S", d.hold_s)),
            stop_confirm=int(e.get("STOP_CONFIRM", d.stop_confirm)),
            command_ttl_s=int(e.get("COMMAND_TTL_S", d.command_ttl_s)),
            max_age_s=float(e.get("MAX_AGE_S", d.max_age_s)),
            max_future_s=float(e.get("MAX_FUTURE_S", d.max_future_s)),
            max_gap_s=float(e.get("MAX_GAP_S", d.max_gap_s)),
            offline_after_s=float(e.get("OFFLINE_AFTER_S", d.offline_after_s)),
            db_path=e.get("DB_PATH", d.db_path),
            api_host=e.get("API_HOST", d.api_host),
            api_port=int(e.get("API_PORT", d.api_port)),
        )