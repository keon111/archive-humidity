"""Повний цикл обробника без мережі: подія -> запис -> правило -> команда -> ACK -> стан.

Позначки T1..T10 відповідають матриці тестів з розділу 7 методичних вказівок,
адаптованій до варіанта 12 (вологість, пороги 65/55 %, вікно 5 хв).
"""
import json
import os
import tempfile
import unittest

import helpers
from contract import iso
from helpers import DEV, Rig, ack, at, make_cfg, telemetry
from store import Store

ON, OFF = "dehumidify_on", "dehumidify_off"


class T1_T3_Rule(unittest.TestCase):
    def test_t1_start_after_five_minutes_single_command(self):
        r = Rig()
        r.feed([70.0] * 30)  # t=0..290: ще немає 5 хв
        self.assertEqual(r.commands(), [])
        res = r.feed([70.0], start=300)  # t=300 -> старт
        self.assertEqual(res, [("accepted", ON)])
        self.assertEqual(len(r.commands(ON)), 1)
        self.assertEqual(r.published[0][0], "user/feeds/archive-command")
        self.assertEqual(r.published[0][1]["action"], ON)
        r.feed([70.0] * 5, start=310)  # далі високо — нових команд немає
        self.assertEqual(len(r.commands()), 1)

    def test_t2_boundary_65_no_command(self):
        r = Rig()
        r.feed([65.0] * 100)  # 1000 с рівно на межі
        self.assertEqual(r.commands(), [])
        r2 = Rig()
        r2.feed([65.1] * 30)  # 290 с — менше за 5 хв
        self.assertEqual(r2.commands(), [])

    def test_t3_stop_only_after_two_values_below_55(self):
        r = Rig()
        r.feed([70.0] * 31)
        self.assertEqual(len(r.commands(ON)), 1)
        r.feed([55.0, 55.0, 54.9, 60.0, 54.9], start=310)  # 55.0 не зупиняє; 54.9 одиночне — ні
        self.assertEqual(r.commands(OFF), [])
        r.feed([54.8], start=360)
        self.assertEqual(len(r.commands(OFF)), 1)

    def test_gap_and_no_data_do_not_count_as_normal_or_continuous(self):
        r = Rig()
        r.feed([70.0] * 11)  # t=0..100
        # t=110..190: усі датчики несправні -> фіксуються як fault, правилу не передаються
        for t in range(110, 200, 10):
            raw = json.loads(telemetry(t, None, quality="no_data", n_valid=0))
            raw.pop("value"); raw.pop("temperature")
            self.assertEqual(r.proc.handle_telemetry(json.dumps(raw), now=at(t + 1)), ("fault", "no_data"))
        self.assertEqual(sum(1 for x in r.store.rejected(100) if x["reason"] == "no_data"), 9)
        r.feed([70.0] * 29, start=200)  # відлік почався заново з t=200
        self.assertEqual(r.commands(), [])  # t=480 < 500
        r.feed([70.0], start=490)
        r.feed([70.0] * 2, start=500)
        self.assertEqual(len(r.commands(ON)), 1)


class T4_T6_T9_Input(unittest.TestCase):
    def test_t4_duplicate_event_id(self):
        r = Rig()
        r.feed([70.0] * 31)
        self.assertEqual(len(r.commands()), 1)
        again = r.proc.handle_telemetry(telemetry(300, 70.0), now=at(302))
        self.assertEqual(again[0], "duplicate")
        self.assertEqual(r.store.count_events(DEV), 31)
        self.assertEqual(len(r.commands()), 1)  # жодної додаткової команди

    def test_t5_invalid_payload_rejected_state_unchanged(self):
        r = Rig()
        r.feed([70.0] * 5)
        before = r.proc.state
        for raw in [telemetry(50, "70.0"), telemetry(50, True), telemetry(50, 140.0),
                    telemetry(50, 70.0, unit="C"), "garbage", telemetry(50, 70.0, schema_version=9)]:
            res = r.proc.handle_telemetry(raw, now=at(51))
            self.assertEqual(res[0], "rejected", raw)
        self.assertEqual(r.proc.state, before)
        self.assertEqual(r.store.count_events(DEV), 5)
        self.assertEqual(len(r.store.rejected(100)), 6)

    def test_t6_device_id_mismatch_logged(self):
        r = Rig()
        res = r.proc.handle_telemetry(telemetry(0, 70.0, device_id="cold-07"), now=at(1))
        self.assertEqual(res, ("rejected", "device_mismatch"))
        row = r.store.rejected(1)[0]
        self.assertEqual((row["kind"], row["reason"]), ("telemetry", "device_mismatch"))
        self.assertEqual(r.store.count_events(DEV), 0)

    def test_t9_stale_and_future_events_rejected(self):
        r = Rig()
        self.assertEqual(r.proc.handle_telemetry(telemetry(0, 70.0), now=at(500)), ("rejected", "stale"))
        self.assertEqual(r.proc.handle_telemetry(telemetry(900, 70.0), now=at(500)), ("rejected", "future"))
        self.assertEqual(r.store.count_events(DEV), 0)

    def test_out_of_order_event_stored_but_rule_untouched(self):
        r = Rig()
        r.feed([70.0] * 11)  # t=0..100
        st = r.proc.state
        res = r.proc.handle_telemetry(telemetry(55, 40.0, eid="late-1"), now=at(102))
        self.assertEqual(res, ("accepted", "out_of_order"))
        self.assertEqual(r.proc.state, st)
        self.assertEqual(r.store.count_events(DEV), 12)


class T7_T8_Commands(unittest.TestCase):
    def _active_rig(self):
        r = Rig()
        r.feed([70.0] * 31)
        cmd = r.commands(ON)[0]
        self.assertEqual(cmd["status"], "sent")
        return r, cmd

    def test_ack_applies_only_with_correct_command_id(self):
        r, cmd = self._active_rig()
        self.assertEqual(r.proc.handle_ack(ack("cmd-doesnotexist", 305), now=at(306)),
                         ("rejected", "unknown_command"))
        self.assertEqual(r.proc.handle_ack(ack(cmd["command_id"], 305, device_id="other"), now=at(306))[0],
                         "rejected")
        self.assertEqual(r.store.get_command(cmd["command_id"])["status"], "sent")  # не applied!
        self.assertEqual(r.proc.handle_ack(ack(cmd["command_id"], 305), now=at(306)), ("accepted", "applied"))
        done = r.store.get_command(cmd["command_id"])
        self.assertEqual((done["status"], done["ack_at"], done["late_ack"]), ("applied", iso(at(305)), 0))
        # повторний ACK нічого не змінює
        self.assertEqual(r.proc.handle_ack(ack(cmd["command_id"], 309, status="rejected"), now=at(310))[0],
                         "duplicate_ack")
        self.assertEqual(r.store.get_command(cmd["command_id"])["status"], "applied")

    def test_rejected_ack_is_recorded_with_reason(self):
        r, cmd = self._active_rig()
        r.proc.handle_ack(ack(cmd["command_id"], 305, status="rejected", reason="expired"), now=at(306))
        row = r.store.get_command(cmd["command_id"])
        self.assertEqual((row["status"], row["ack_reason"]), ("rejected", "expired"))

    def test_t7_no_ack_becomes_unknown_not_applied(self):
        r, cmd = self._active_rig()
        r.proc.tick(at(301 + r.cfg.command_ttl_s))  # рівно дедлайн — ще очікуємо
        self.assertEqual(r.store.get_command(cmd["command_id"])["status"], "sent")
        r.proc.tick(at(302 + r.cfg.command_ttl_s))  # після дедлайну
        self.assertEqual(r.store.get_command(cmd["command_id"])["status"], "unknown")
        view = r.proc.state_view(at(335))
        self.assertEqual(view["last_command"]["status"], "unknown")
        self.assertNotEqual(view["last_command"]["status"], "applied")

    def test_late_ack_after_unknown_is_flagged(self):
        r, cmd = self._active_rig()
        r.proc.tick(at(340))
        self.assertEqual(r.store.get_command(cmd["command_id"])["status"], "unknown")
        self.assertEqual(r.proc.handle_ack(ack(cmd["command_id"], 338), now=at(345)), ("accepted", "applied"))
        row = r.store.get_command(cmd["command_id"])
        self.assertEqual((row["status"], row["late_ack"]), ("applied", 1))

    def test_t8_broker_down_then_recovery_single_retry_no_double_action(self):
        r = Rig()
        r.broker_up = False
        r.feed([70.0] * 31)  # правило спрацювало, але publish не вдався
        c = r.commands(ON)
        self.assertEqual((len(c), c[0]["status"]), (1, "created"))
        self.assertEqual(r.published, [])
        r.feed([70.0] * 4, start=310)  # далі високо — правило не створює нових команд
        r.proc.tick(at(341))
        self.assertEqual(r.commands(ON)[0]["status"], "expired")  # точно не відправлено

        r.broker_up = True  # зв'язок відновлено; пристрій досі повідомляє actuator=off
        for t in range(350, 371, 10):
            r.feed([70.0], start=t)
            r.proc.tick(at(t + 1))
        cmds = r.commands(ON)
        self.assertEqual([x["status"] for x in cmds], ["expired", "sent"])  # рівно одна повторна
        for t in range(380, 391, 10):  # поки нова команда очікує ACK, дублів немає
            r.feed([70.0], start=t)
            r.proc.tick(at(t + 1))
        self.assertEqual(len(r.commands(ON)), 2)

    def test_reconcile_after_device_restart(self):
        """Пристрій перезавантажився (actuator=off), хоча бажано on -> одна нова команда."""
        r = Rig()
        r.feed([70.0] * 31)
        cmd = r.commands(ON)[0]
        r.proc.handle_ack(ack(cmd["command_id"], 305), now=at(306))
        r.feed([70.0] * 3, start=310, actuator="on")  # все гаразд: розбіжності немає
        r.proc.tick(at(341))
        self.assertEqual(len(r.commands(ON)), 1)
        for t in range(400, 421, 10):  # після рестарту пристрій звітує actuator=off
            r.feed([70.0], start=t, actuator="off")
            r.proc.tick(at(t + 1))
        cmds = r.commands(ON)
        self.assertEqual(len(cmds), 2)  # рівно одна повторна команда, поки та очікує ACK
        r.proc.handle_ack(ack(cmds[1]["command_id"], 405), now=at(406))
        for t in range(430, 521, 10):  # пристрій відновив стан і звітує on -> тиша
            r.feed([70.0], start=t, actuator="on")
            r.proc.tick(at(t + 1))
        self.assertEqual(len(r.commands(ON)), 2)
        self.assertEqual(r.commands(ON)[1]["status"], "applied")

    def test_offline_device_gets_no_reconcile_command(self):
        r = Rig()
        r.feed([70.0] * 31)
        cmd = r.commands(ON)[0]
        r.proc.handle_ack(ack(cmd["command_id"], 305), now=at(306))
        r.proc.tick(at(1000))  # останній event давно — пристрій offline
        self.assertEqual(len(r.commands()), 1)
        self.assertFalse(r.proc.state_view(at(1000))["online"])


class T10_Restart(unittest.TestCase):
    def test_t10_processor_restart_restores_rule_state_and_history(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "archive.db")
            r1 = Rig(store=Store(path))
            r1.feed([70.0] * 20)  # t=0..190, до старту ще далеко
            r1.store.close()

            r2 = Rig(store=Store(path))  # «перезапуск обробника»
            self.assertTrue(r2.proc.state.high_since == 0.0 + helpers.at(0).timestamp())
            self.assertEqual(r2.store.count_events(DEV), 20)  # історія збережена
            r2.feed([70.0] * 12, start=200)  # t=200..310
            self.assertEqual(len(r2.commands(ON)), 1)  # старт рівно за 300 с від початку, а не від рестарту
            r2.store.close()


class StateView(unittest.TestCase):
    def test_state_view_fields(self):
        r = Rig()
        r.feed([70.0] * 3)
        v = r.proc.state_view(at(25))
        self.assertTrue(v["online"])
        self.assertEqual((v["source"], v["reported_actuator"], v["events_total"]), ("simulated", "off", 3))
        self.assertEqual(v["rule"]["desired_actuator"], "off")
        self.assertEqual(v["rule"]["high_for_s"], 20.0)
        self.assertFalse(r.proc.state_view(at(200))["online"])


if __name__ == "__main__":
    unittest.main()
