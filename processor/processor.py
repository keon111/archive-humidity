"""Обробник подій: валідація -> сховище -> правило -> команда -> ACK -> стан для API.

Клас Processor не знає про MQTT і HTTP: publish передається ззовні, час — параметром.
Тому весь цикл перевіряється юніт-тестами без мережі (tests/test_processor.py).

Стани команди:
  created --(publish ok)--> sent --(ACK applied)--> applied
                              |--(ACK rejected)--> rejected
                              |--(немає ACK до expires_at)--> unknown   (невідомо, чи виконано)
  created --(publish не вдався до expires_at)--> expired               (точно не відправлено)
Пізній ACK для unknown/expired фіксується як applied/rejected з прапорцем late_ack.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from config import Config
from contract import (ValidationError, iso, new_command, parse_iso_utc, validate_ack,
                      validate_telemetry)
from rule import ACTION_OFF, ACTION_ON, RuleParams, RuleState, advance
from store import PENDING, Store

log = logging.getLogger("processor")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Processor:
    def __init__(self, cfg: Config, store: Store, publish: Callable[[str, str], bool],
                 clock: Callable[[], datetime] = utcnow):
        self.cfg = cfg
        self.store = store
        self._publish = publish
        self._clock = clock
        self._lock = threading.RLock()
        self.params = RuleParams(cfg.high_rh, cfg.low_rh, cfg.hold_s, cfg.stop_confirm, cfg.max_gap_s)
        saved = store.load_rule_state(cfg.device_id)
        self.state = RuleState.from_json(saved) if saved else RuleState()
        if saved:
            log.info("стан правила відновлено з БД: %s", self.state)

    # ------------------------------------------------------------------ телеметрія
    def handle_telemetry(self, raw: str | bytes, now: Optional[datetime] = None) -> tuple[str, str]:
        """Повертає (результат, деталь): accepted | duplicate | rejected | fault."""
        with self._lock:
            now = now or self._clock()
            try:
                ev = validate_telemetry(raw, self.cfg, now)
            except ValidationError as e:
                self.store.insert_rejected(iso(now), "telemetry", e.reason, e.detail, raw)
                log.warning("telemetry відхилено: %s", e)
                return "rejected", e.reason

            if ev["value"] is None:  # усі датчики несправні: фіксуємо, правилу не віддаємо
                self.store.insert_rejected(iso(now), "telemetry", "no_data", "all sensors failed", raw)
                log.warning("event %s: no_data (усі датчики несправні)", ev["event_id"])
                return "fault", "no_data"

            if not self.store.insert_event_once(ev, iso(now)):
                log.info("event %s: дублікат — ігнорується", ev["event_id"])
                return "duplicate", ""

            st = self.state
            if st.last_ts is not None and ev["observed_ts"] < st.last_ts:
                # подія записана в історію, але правило вже пішло далі за часом
                log.info("event %s: out_of_order — правило не змінюється", ev["event_id"])
                return "accepted", "out_of_order"

            new_state, action = advance(st, ev["observed_ts"], ev["value"], self.params)
            self.state = new_state
            self.store.save_rule_state(self.cfg.device_id, new_state.to_json(), iso(now))
            log.info("event %s value=%.1f%% q=%s -> rule active=%s high_since=%s action=%s",
                     ev["event_id"], ev["value"], ev["quality"], new_state.active,
                     new_state.high_since, action)
            if action:
                self.issue_command(action, now)
            return "accepted", action or ""

    # ------------------------------------------------------------------ команди
    def issue_command(self, action: str, now: Optional[datetime] = None) -> str:
        with self._lock:
            now = now or self._clock()
            cmd = new_command(self.cfg.device_id, action, now, self.cfg.command_ttl_s)
            self.store.insert_command(cmd, "created")
            try:
                ok = bool(self._publish(self.cfg.topic_command, json.dumps(cmd, separators=(",", ":"))))
            except Exception as e:  # noqa: BLE001 - мережа не повинна валити обробник
                log.error("publish команди не вдався: %s", e)
                ok = False
            if ok:
                self.store.set_command_status(cmd["command_id"], "sent", only_from=("created",))
                log.info("command %s %s -> sent (TTL %ss)", cmd["command_id"], action, self.cfg.command_ttl_s)
            else:
                log.warning("command %s %s: лишається created (немає зв'язку з брокером)",
                            cmd["command_id"], action)
            return cmd["command_id"]

    def handle_ack(self, raw: str | bytes, now: Optional[datetime] = None) -> tuple[str, str]:
        with self._lock:
            now = now or self._clock()
            try:
                ack = validate_ack(raw, self.cfg, now)
            except ValidationError as e:
                self.store.insert_rejected(iso(now), "ack", e.reason, e.detail, raw)
                log.warning("ack відхилено: %s", e)
                return "rejected", e.reason
            cmd = self.store.get_command(ack["command_id"])
            if cmd is None:
                self.store.insert_rejected(iso(now), "ack", "unknown_command", ack["command_id"], raw)
                log.warning("ack для невідомого command_id %s", ack["command_id"])
                return "rejected", "unknown_command"
            if cmd["status"] in ("applied", "rejected"):
                return "duplicate_ack", cmd["status"]  # результат уже зафіксовано

            late = cmd["status"] in ("unknown", "expired")
            changed = self.store.set_command_status(
                ack["command_id"], ack["status"], ack_at=ack["ack_at"], ack_reason=ack["reason"],
                late=late, only_from=PENDING + ("unknown", "expired"))
            log.info("command %s <- ACK %s%s", ack["command_id"], ack["status"], " (late)" if late else "")
            return ("accepted", ack["status"]) if changed else ("duplicate_ack", cmd["status"])

    # ------------------------------------------------------------------ таймаути й узгодження
    def tick(self, now: Optional[datetime] = None) -> None:
        """Викликається періодично: таймаут ACK, потім узгодження стану виконавця."""
        with self._lock:
            now = now or self._clock()
            for c in self.store.pending_commands(self.cfg.device_id):
                if now > parse_iso_utc(c["expires_at"]):
                    final = "expired" if c["status"] == "created" else "unknown"
                    if self.store.set_command_status(c["command_id"], final, only_from=(c["status"],)):
                        log.warning("command %s: немає ACK до %s -> %s", c["command_id"],
                                    c["expires_at"], final)
            self._reconcile(now)

    def _desired(self) -> str:
        return "on" if self.state.active else "off"

    def _reconcile(self, now: datetime) -> None:
        """Якщо пристрій повідомляє стан, відмінний від бажаного (перезапуск, втрачена команда),
        і жодна команда не очікує ACK — видати команду ще раз (не частіше за min_interval)."""
        dev = self.cfg.device_id
        last = self.store.last_event(dev)
        if not last or self.store.pending_commands(dev):
            return
        observed = parse_iso_utc(last["observed_at"])
        if (now - parse_iso_utc(last["received_at"])).total_seconds() > self.cfg.offline_after_s:
            return  # від пристрою давно нічого не приходило — командувати нікому
        desired = self._desired()
        if last["actuator"] == desired:
            return
        lc = self.store.last_command(dev)
        if lc:
            ref = parse_iso_utc(lc["ack_at"]) if lc["status"] == "applied" and lc["ack_at"] \
                else parse_iso_utc(lc["expires_at"])
            # подія повинна бути зроблена ПІСЛЯ останньої команди, інакше вона лише відстає
            if (observed - ref).total_seconds() < self.cfg.reconcile_margin_s:
                return
            if (now - parse_iso_utc(lc["issued_at"])).total_seconds() < self.cfg.reconcile_min_interval_s:
                return
        log.warning("розбіжність: пристрій=%s, бажано=%s -> повторна команда", last["actuator"], desired)
        self.issue_command(ACTION_ON if desired == "on" else ACTION_OFF, now)

    # ------------------------------------------------------------------ стан для API
    def state_view(self, now: Optional[datetime] = None) -> dict:
        with self._lock:
            now = now or self._clock()
            dev = self.cfg.device_id
            last = self.store.last_event(dev)
            lc = self.store.last_command(dev)
            age = None
            lag = None
            online = False
            if last:
                received = parse_iso_utc(last["received_at"])
                age = round((now - received).total_seconds(), 1)  # давність за часом прийому
                lag = round((received - parse_iso_utc(last["observed_at"])).total_seconds(), 1)
                online = age <= self.cfg.offline_after_s
            st = self.state
            high_for = None
            if st.high_since is not None and st.last_ts is not None:
                high_for = round(st.last_ts - st.high_since, 1)
            return {
                "device_id": dev,
                "now": iso(now),
                "online": online,
                "data_age_s": age,
                "clock_lag_s": lag,  # прийом мінус observed_at: відставання/розбіжність годинника вузла
                "source": last["source"] if last else None,
                "rule": {
                    "desired_actuator": self._desired(),
                    "high_for_s": high_for,
                    "hold_s": self.cfg.hold_s,
                    "low_count": st.low_count,
                    "thresholds": {"start_above": self.cfg.high_rh, "stop_below": self.cfg.low_rh},
                },
                "reported_actuator": last["actuator"] if last else None,
                "last_command": lc,
                "events_total": self.store.count_events(dev),
            }
