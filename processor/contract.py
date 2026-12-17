"""Контракти повідомлень: перевірка телеметрії та ACK, побудова команди.

Телеметрія (вузол -> обробник), schema_version=1:
  {"schema_version":1,"event_id":"archive-12-3fa9c21b-000007","device_id":"archive-12",
   "observed_at":"2026-12-15T12:00:00Z","metric":"humidity","unit":"%","source":"simulated",
   "quality":"ok","n_valid":3,"actuator":"off","value":61.0,"temperature":20.0,
   "sensors":[{"id":1,"ok":true,"rh":60.0,"t":20.0}, ...]}
Команда (обробник -> вузол):
  {"schema_version":1,"command_id":"cmd-1a2b3c4d5e6f","device_id":"archive-12",
   "action":"dehumidify_on","issued_at":"...Z","expires_at":"...Z"}
ACK (вузол -> обробник):
  {"schema_version":1,"command_id":"cmd-...","device_id":"archive-12","status":"applied",
   "reason":"","duplicate":false,"actuator":"on","ack_at":"...Z"}
"""
from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from config import Config

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SOURCES = {"simulated", "modeled_adc", "sensor"}
QUALITIES = {"ok", "degraded", "no_data"}
ACK_STATUSES = {"applied", "rejected"}
ACTIONS = {"dehumidify_on", "dehumidify_off"}


class ValidationError(Exception):
    """Подію відхилено; reason — короткий машинний код причини (пишеться в журнал)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(s: Any) -> datetime:
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", s):
        raise ValidationError("bad_time", f"not UTC ISO-8601 with Z: {s!r}")
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as e:
        raise ValidationError("bad_time", str(e)) from e


def unwrap_envelope(raw: str | bytes) -> str | bytes:
    """Adafruit IO зазвичай віддає вже витягнуте значення. Якщо ж прийшов конверт
    {"value":"<JSON-рядок>"} (єдиний ключ value зі строкою) — розпаковуємо; інакше повертаємо як є."""
    try:
        o = json.loads(raw)
    except (ValueError, TypeError):
        return raw
    if isinstance(o, dict) and set(o) == {"value"} and isinstance(o["value"], str):
        return o["value"]
    return raw


def _load_json(raw: str | bytes, limit: int) -> dict:
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > limit:
        raise ValidationError("too_large", f"{len(raw)} bytes")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValidationError("bad_json", str(e)) from e
    if not isinstance(obj, dict):
        raise ValidationError("bad_json", "payload is not an object")
    return obj


def _number(v: Any, name: str) -> float:
    # bool є підкласом int у Python — окремо відхиляємо; текст і NaN/Inf теж
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValidationError("bad_type", f"{name} must be a number, got {type(v).__name__}")
    v = float(v)
    if not math.isfinite(v):
        raise ValidationError("bad_value", f"{name} is not finite")
    return v


def validate_telemetry(raw: str | bytes, cfg: Config, now: datetime) -> dict:
    """Повертає нормалізовану подію або піднімає ValidationError.

    Для quality == "no_data" (усі датчики несправні) значення value немає: повертається
    подія з value=None, її обробник не передає правилу.
    """
    o = _load_json(raw, cfg.max_payload_bytes)
    if o.get("schema_version") != 1:
        raise ValidationError("bad_schema", f"schema_version={o.get('schema_version')!r}")
    eid = o.get("event_id")
    if not isinstance(eid, str) or not ID_RE.match(eid):
        raise ValidationError("bad_event_id", repr(eid))
    # У Adafruit IO тема — це фід, а не пристрій, тому device_id з payload
    # звіряємо з тим, який обробник обслуговує.
    if o.get("device_id") != cfg.device_id:
        raise ValidationError("device_mismatch", f"payload={o.get('device_id')!r} expected={cfg.device_id!r}")
    if o.get("metric") != "humidity":
        raise ValidationError("bad_metric", repr(o.get("metric")))
    if o.get("unit") != "%":
        raise ValidationError("bad_unit", repr(o.get("unit")))
    if o.get("source") not in SOURCES:
        raise ValidationError("bad_source", repr(o.get("source")))
    quality = o.get("quality")
    if quality not in QUALITIES:
        raise ValidationError("bad_quality", repr(quality))
    n_valid = o.get("n_valid")
    if isinstance(n_valid, bool) or not isinstance(n_valid, int) or not 0 <= n_valid <= 3:
        raise ValidationError("bad_n_valid", repr(n_valid))
    actuator = o.get("actuator")
    if actuator not in ("on", "off"):
        raise ValidationError("bad_actuator", repr(actuator))

    observed = parse_iso_utc(o.get("observed_at"))
    age = (now - observed).total_seconds()
    if age > cfg.max_age_s:
        raise ValidationError("stale", f"age={age:.0f}s > {cfg.max_age_s:.0f}s")
    if age < -cfg.max_future_s:
        raise ValidationError("future", f"{-age:.0f}s ahead")

    value = None
    temperature = None
    if quality == "no_data":
        if n_valid != 0 or o.get("value") is not None:
            raise ValidationError("inconsistent", "no_data with value/n_valid")
    else:
        if n_valid == 0:
            raise ValidationError("inconsistent", "value present but n_valid=0")
        value = _number(o.get("value"), "value")
        if not 0.0 <= value <= 100.0:
            raise ValidationError("out_of_range", f"value={value}")
        if o.get("temperature") is not None:
            temperature = _number(o["temperature"], "temperature")
            if not -40.0 <= temperature <= 80.0:
                raise ValidationError("out_of_range", f"temperature={temperature}")

    return {
        "event_id": eid,
        "device_id": o["device_id"],
        "observed_at": iso(observed),
        "observed_ts": observed.timestamp(),
        "metric": "humidity",
        "value": value,
        "unit": "%",
        "source": o["source"],
        "quality": quality,
        "n_valid": n_valid,
        "actuator": actuator,
        "temperature": temperature,
        "payload": json.dumps(o, ensure_ascii=False, separators=(",", ":")),
    }


def new_command(device_id: str, action: str, now: datetime, ttl_s: int) -> dict:
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    return {
        "schema_version": 1,
        "command_id": "cmd-" + uuid.uuid4().hex[:12],
        "device_id": device_id,
        "action": action,
        "issued_at": iso(now),
        "expires_at": iso(now + timedelta(seconds=ttl_s)),
    }


def validate_ack(raw: str | bytes, cfg: Config, now: datetime) -> dict:
    o = _load_json(raw, cfg.max_payload_bytes)
    cid = o.get("command_id")
    if not isinstance(cid, str) or not ID_RE.match(cid):
        raise ValidationError("bad_command_id", repr(cid))
    if o.get("device_id") != cfg.device_id:
        raise ValidationError("device_mismatch", repr(o.get("device_id")))
    status = o.get("status")
    if status not in ACK_STATUSES:
        raise ValidationError("bad_status", repr(status))
    # ack_at необов'язковий (вузол без NTP-часу його не ставить): тоді — час прийому
    ack_at = parse_iso_utc(o["ack_at"]) if o.get("ack_at") is not None else now
    actuator = o.get("actuator")
    if actuator not in (None, "on", "off"):
        raise ValidationError("bad_actuator", repr(actuator))
    reason = o.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 32:
        raise ValidationError("bad_reason", repr(reason))
    return {
        "command_id": cid,
        "status": status,
        "reason": reason,
        "duplicate": bool(o.get("duplicate", False)),
        "actuator": actuator,
        "ack_at": iso(ack_at),
    }
