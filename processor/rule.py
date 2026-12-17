"""Чиста логіка правила варіанта 12 «Вологість архіву» (без БД, MQTT і годинника).

Специфікація (границі та час задані явно):
  * Старт осушення: агрегована вологість СТРОГО > high_rh (65 %) безперервно не менше
    hold_s (300 с = 5 хв) за observed_at подій. Будь-яке значення <= 65 % скидає відлік.
    Значення рівно 65.0 % НЕ запускає осушення.
  * Стоп: stop_confirm (2) послідовних значень СТРОГО < low_rh (55 %). Значення
    рівно 55.0 % НЕ зупиняє. Між 55 і 65 % (гістерезис) стан не змінюється.
  * Розрив: якщо між двома валідними подіями більше max_gap_s, безперервність
    втрачена — відлік старту і лічильник зупинки починаються заново. Пропущені,
    невалідні й застарілі події не рахуються як «нормальні» (advance не викликається).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Optional

ACTION_ON = "dehumidify_on"
ACTION_OFF = "dehumidify_off"


@dataclass(frozen=True)
class RuleParams:
    high_rh: float = 65.0
    low_rh: float = 55.0
    hold_s: float = 300.0
    stop_confirm: int = 2
    max_gap_s: float = 45.0


@dataclass(frozen=True)
class RuleState:
    active: bool = False               # осушення має працювати (бажаний стан)
    high_since: Optional[float] = None  # epoch початку безперервного >high_rh
    last_ts: Optional[float] = None     # epoch останньої врахованої події
    low_count: int = 0                  # послідовних значень <low_rh (коли active)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @staticmethod
    def from_json(s: str) -> "RuleState":
        d = json.loads(s)
        return RuleState(
            active=bool(d.get("active", False)),
            high_since=d.get("high_since"),
            last_ts=d.get("last_ts"),
            low_count=int(d.get("low_count", 0)),
        )


def advance(
    state: RuleState, ts: float, value: float, p: RuleParams
) -> tuple[RuleState, Optional[str]]:
    """Один крок автомата. ts — epoch-секунди observed_at, value — % RH.

    Повертає (новий стан, дія | None). Подію зі ts < last_ts викликач відсікає раніше.
    """
    high_since = state.high_since
    low_count = state.low_count

    # розрив у даних: безперервність втрачено
    if state.last_ts is not None and ts - state.last_ts > p.max_gap_s:
        high_since = None
        low_count = 0

    if not state.active:
        if value > p.high_rh:
            if high_since is None:
                high_since = ts
            if ts - high_since >= p.hold_s:
                return RuleState(True, None, ts, 0), ACTION_ON
        else:
            high_since = None
        return RuleState(False, high_since, ts, 0), None

    # active: чекаємо стійкого падіння нижче low_rh
    if value < p.low_rh:
        low_count += 1
        if low_count >= p.stop_confirm:
            return RuleState(False, None, ts, 0), ACTION_OFF
    else:
        low_count = 0
    return RuleState(True, None, ts, low_count), None
