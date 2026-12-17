"""Спільні допоміжні засоби тестів: фабрика повідомлень і стенд без мережі."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import Config  # noqa: E402
from contract import iso  # noqa: E402
from processor import Processor  # noqa: E402
from store import Store  # noqa: E402

BASE = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
DEV = "archive-12"


def at(offset_s: float) -> datetime:
    return BASE + timedelta(seconds=offset_s)


def make_cfg(**kw) -> Config:
    return Config(aio_username="user", aio_key="key", **kw)


def telemetry(offset_s: float, value, eid: str | None = None, **over) -> str:
    o = {
        "schema_version": 1,
        "event_id": eid or f"{DEV}-t-{int(offset_s):06d}",
        "device_id": DEV,
        "observed_at": iso(at(offset_s)),
        "metric": "humidity",
        "unit": "%",
        "source": "simulated",
        "quality": "ok",
        "n_valid": 3,
        "actuator": "off",
        "value": value,
        "temperature": 20.0,
    }
    o.update(over)
    return json.dumps(o)


def ack(command_id: str, offset_s: float, status: str = "applied", **over) -> str:
    o = {
        "schema_version": 1, "command_id": command_id, "device_id": DEV, "status": status,
        "reason": "", "duplicate": False, "actuator": "on", "ack_at": iso(at(offset_s)),
    }
    o.update(over)
    return json.dumps(o)


class Rig:
    """Обробник + SQLite + «брокер», що запам'ятовує опубліковані команди."""

    def __init__(self, cfg: Config | None = None, store: Store | None = None):
        self.cfg = cfg or make_cfg()
        self.store = store or Store(":memory:")
        self.published: list[tuple[str, dict]] = []
        self.broker_up = True
        self.proc = Processor(self.cfg, self.store, self._publish)

    def _publish(self, topic: str, payload: str) -> bool:
        if not self.broker_up:
            return False
        self.published.append((topic, json.loads(payload)))
        return True

    def feed(self, values, start: float = 0, step: float = 10, **over):
        """Подає значення з кроком step; «зараз» = observed_at + 1 с. Повертає список результатів."""
        out = []
        for i, v in enumerate(values):
            t = start + i * step
            out.append(self.proc.handle_telemetry(telemetry(t, v, **over), now=at(t + 1)))
        return out

    def commands(self, action: str | None = None):
        rows = self.store.commands(DEV, 100)[::-1]
        return [c for c in rows if action is None or c["action"] == action]
