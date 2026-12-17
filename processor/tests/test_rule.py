"""Чисті тести правила «>65 % 5 хв -> осушення; <55 % -> стоп» (без БД і MQTT)."""
import unittest

import helpers  # noqa: F401  (додає шлях до модулів)
from rule import ACTION_OFF, ACTION_ON, RuleParams, RuleState, advance

P = RuleParams()  # 65 / 55, 300 с, 2 значення, розрив 45 с


def run(values, start=0.0, step=10.0, state=None):
    st = state or RuleState()
    actions = []
    for i, v in enumerate(values):
        st, a = advance(st, start + i * step, v, P)
        actions.append(a)
    return st, actions


class RuleTests(unittest.TestCase):
    def test_start_exactly_at_hold(self):
        # значення >65 з t=0; крок 10 с: на t=300 (31-ше значення) — старт, раніше ні
        st, acts = run([70.0] * 31)
        self.assertEqual(acts.index(ACTION_ON), 30)
        self.assertEqual(acts.count(ACTION_ON), 1)
        self.assertTrue(st.active)

    def test_no_start_just_before_hold(self):
        st, acts = run([70.0] * 30)  # t=0..290
        self.assertEqual([a for a in acts if a], [])
        self.assertFalse(st.active)

    def test_boundary_65_does_not_start(self):
        _, acts = run([65.0] * 100)
        self.assertEqual([a for a in acts if a], [])

    def test_dip_resets_window(self):
        # провал на t=200, нова серія >65 стартує з t=210
        values = [70.0] * 20 + [65.0] + [70.0] * 30  # остання подія t=500 -> лише 290 с
        _, acts = run(values)
        self.assertEqual([a for a in acts if a], [])
        _, acts = run(values + [70.0])  # t=510 -> рівно 300 с від повернення
        self.assertEqual(acts.count(ACTION_ON), 1)

    def test_hysteresis_band_keeps_state(self):
        st, _ = run([70.0] * 31)
        st, acts = run([60.0, 56.0, 64.9, 55.0, 55.0, 60.0], start=310, state=st)
        self.assertTrue(st.active)
        self.assertEqual([a for a in acts if a], [])

    def test_stop_needs_two_consecutive_below_55(self):
        st, _ = run([70.0] * 31)
        st, acts = run([54.9, 60.0, 54.9, 54.8], start=310, state=st)
        self.assertEqual(acts, [None, None, None, ACTION_OFF])
        self.assertFalse(st.active)

    def test_boundary_55_does_not_stop(self):
        st, _ = run([70.0] * 31)
        st, acts = run([55.0] * 10, start=310, state=st)
        self.assertTrue(st.active)
        self.assertEqual([a for a in acts if a], [])

    def test_gap_breaks_window(self):
        st, _ = run([70.0] * 11)  # t=0..100
        st, acts = run([70.0] * 31, start=200, state=st)  # розрив 100 с > 45 с
        self.assertEqual(acts.index(ACTION_ON), 30)  # новий відлік від t=200 -> старт на t=500

    def test_state_json_roundtrip(self):
        st, _ = run([70.0] * 15)
        self.assertEqual(RuleState.from_json(st.to_json()), st)


if __name__ == "__main__":
    unittest.main()
