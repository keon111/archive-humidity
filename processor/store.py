"""Сховище SQLite: історія подій (ідемпотентність за event_id), команди, стан правила,
журнал відхилених повідомлень. Усі запити параметризовані."""
from __future__ import annotations

import sqlite3
import threading
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  event_id    TEXT PRIMARY KEY,
  device_id   TEXT NOT NULL,
  observed_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  metric      TEXT NOT NULL,
  value       REAL NOT NULL,
  unit        TEXT NOT NULL,
  source      TEXT NOT NULL,
  quality     TEXT NOT NULL,
  n_valid     INTEGER NOT NULL,
  actuator    TEXT NOT NULL,
  temperature REAL,
  payload     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_device_time ON events(device_id, observed_at);

CREATE TABLE IF NOT EXISTS commands (
  command_id TEXT PRIMARY KEY,
  device_id  TEXT NOT NULL,
  action     TEXT NOT NULL,
  status     TEXT NOT NULL,   -- created | sent | applied | rejected | expired | unknown
  issued_at  TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  ack_at     TEXT,
  ack_reason TEXT,
  late_ack   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS commands_device_time ON commands(device_id, issued_at);

CREATE TABLE IF NOT EXISTS rule_state (
  device_id  TEXT PRIMARY KEY,
  state_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rejected (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  received_at TEXT NOT NULL,
  kind        TEXT NOT NULL,  -- telemetry | ack
  reason      TEXT NOT NULL,
  detail      TEXT NOT NULL,
  raw         TEXT NOT NULL
);
"""

PENDING = ("created", "sent")


class Store:
    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------- події ----------
    def insert_event_once(self, e: dict, received_at: str) -> bool:
        """True — подію записано; False — event_id уже був (дублікат)."""
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events (event_id, device_id, observed_at, received_at,"
                " metric, value, unit, source, quality, n_valid, actuator, temperature, payload)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (e["event_id"], e["device_id"], e["observed_at"], received_at, e["metric"],
                 e["value"], e["unit"], e["source"], e["quality"], e["n_valid"],
                 e["actuator"], e["temperature"], e["payload"]),
            )
            self._db.commit()
            return cur.rowcount == 1

    def last_event(self, device_id: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM events WHERE device_id=? ORDER BY observed_at DESC, rowid DESC LIMIT 1",
                (device_id,),
            ).fetchone()
        return dict(r) if r else None

    def events(self, device_id: str, limit: int) -> list[dict]:
        """До limit останніх подій, у часовому порядку (від старішої до новішої)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM events WHERE device_id=? ORDER BY observed_at DESC, rowid DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def count_events(self, device_id: str) -> int:
        with self._lock:
            return self._db.execute(
                "SELECT COUNT(*) FROM events WHERE device_id=?", (device_id,)
            ).fetchone()[0]

    # ---------- відхилені ----------
    def insert_rejected(self, received_at: str, kind: str, reason: str, detail: str, raw: Any) -> None:
        raw_s = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        with self._lock:
            self._db.execute(
                "INSERT INTO rejected (received_at, kind, reason, detail, raw) VALUES (?,?,?,?,?)",
                (received_at, kind, reason, detail[:200], raw_s[:1024]),
            )
            self._db.commit()

    def rejected(self, limit: int) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM rejected ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- стан правила ----------
    def save_rule_state(self, device_id: str, state_json: str, updated_at: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO rule_state (device_id, state_json, updated_at) VALUES (?,?,?)"
                " ON CONFLICT(device_id) DO UPDATE SET state_json=excluded.state_json,"
                " updated_at=excluded.updated_at",
                (device_id, state_json, updated_at),
            )
            self._db.commit()

    def load_rule_state(self, device_id: str) -> Optional[str]:
        with self._lock:
            r = self._db.execute(
                "SELECT state_json FROM rule_state WHERE device_id=?", (device_id,)
            ).fetchone()
        return r["state_json"] if r else None

    # ---------- команди ----------
    def insert_command(self, c: dict, status: str = "created") -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO commands (command_id, device_id, action, status, issued_at, expires_at)"
                " VALUES (?,?,?,?,?,?)",
                (c["command_id"], c["device_id"], c["action"], status, c["issued_at"], c["expires_at"]),
            )
            self._db.commit()

    def get_command(self, command_id: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone()
        return dict(r) if r else None

    def set_command_status(self, command_id: str, status: str, ack_at: str | None = None,
                           ack_reason: str | None = None, late: bool = False,
                           only_from: tuple[str, ...] | None = None) -> bool:
        """Умовне оновлення: лише якщо поточний статус входить в only_from (захист від гонок)."""
        sql = "UPDATE commands SET status=?, ack_at=COALESCE(?, ack_at), ack_reason=COALESCE(?, ack_reason), late_ack=? WHERE command_id=?"
        args: list[Any] = [status, ack_at, ack_reason, 1 if late else 0, command_id]
        if only_from:
            sql += " AND status IN (%s)" % ",".join("?" * len(only_from))
            args += list(only_from)
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur.rowcount == 1

    def pending_commands(self, device_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM commands WHERE device_id=? AND status IN ('created','sent')"
                " ORDER BY issued_at", (device_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def last_command(self, device_id: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM commands WHERE device_id=? ORDER BY issued_at DESC, rowid DESC LIMIT 1",
                (device_id,),
            ).fetchone()
        return dict(r) if r else None

    def commands(self, device_id: str, limit: int) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM commands WHERE device_id=? ORDER BY issued_at DESC, rowid DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]
