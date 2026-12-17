"""Тести контрактів повідомлень (T5, T6, T9 з методички — рівень валідації)."""
import json
import unittest

import helpers
from contract import ValidationError, new_command, validate_ack, validate_telemetry
from helpers import BASE, at, ack, telemetry

CFG = helpers.make_cfg()
NOW = at(1)


def reason(raw):
    with unittest.TestCase().assertRaises(ValidationError) as cm:
        validate_telemetry(raw, CFG, NOW)
    return cm.exception.reason


class TelemetryContract(unittest.TestCase):
    def test_valid(self):
        e = validate_telemetry(telemetry(0, 61.5), CFG, NOW)
        self.assertEqual((e["value"], e["unit"], e["source"]), (61.5, "%", "simulated"))

    def test_t5_wrong_types_and_units(self):
        self.assertEqual(reason(telemetry(0, "61.5")), "bad_type")      # текст замість числа
        self.assertEqual(reason(telemetry(0, True)), "bad_type")        # bool — не число
        self.assertEqual(reason(telemetry(0, None)), "bad_type")        # немає value при quality=ok
        self.assertEqual(reason(telemetry(0, 61.5, unit="C")), "bad_unit")
        self.assertEqual(reason(telemetry(0, 61.5, metric="temperature")), "bad_metric")
        self.assertEqual(reason(telemetry(0, 61.5, source="magic")), "bad_source")
        self.assertEqual(reason(telemetry(0, 61.5, quality="great")), "bad_quality")
        self.assertEqual(reason(telemetry(0, 61.5, schema_version=2)), "bad_schema")

    def test_t5_out_of_range_and_nan(self):
        self.assertEqual(reason(telemetry(0, 100.1)), "out_of_range")
        self.assertEqual(reason(telemetry(0, -0.1)), "out_of_range")
        self.assertEqual(reason(telemetry(0, 61.5).replace("61.5", "NaN")), "bad_value")
        self.assertEqual(reason(telemetry(0, 61.5, temperature=95)), "out_of_range")
        validate_telemetry(telemetry(0, 100.0), CFG, NOW)  # межі включно
        validate_telemetry(telemetry(0, 0.0), CFG, NOW)

    def test_t5_malformed(self):
        self.assertEqual(reason("not json"), "bad_json")
        self.assertEqual(reason("[1,2]"), "bad_json")
        self.assertEqual(reason(b"\xff\xfe"), "bad_json")
        self.assertEqual(reason(" " * 2000), "too_large")
        self.assertEqual(reason(telemetry(0, 61.5, event_id="bad id!")), "bad_event_id")

    def test_t6_device_mismatch(self):
        self.assertEqual(reason(telemetry(0, 61.5, device_id="cold-07")), "device_mismatch")

    def test_t9_time_policy(self):
        old = telemetry(-120, 61.5)       # вік 121 с відносно NOW=+1 с -> застаріла
        self.assertEqual(reason(old), "stale")
        edge = telemetry(-119, 61.5)      # вік рівно 120 с -> допустимо
        validate_telemetry(edge, CFG, NOW)
        self.assertEqual(reason(telemetry(200, 61.5)), "future")
        self.assertEqual(reason(telemetry(0, 61.5, observed_at="2026-12-15 12:00:00")), "bad_time")
        self.assertEqual(reason(telemetry(0, 61.5, observed_at="2026-12-15T12:00:00+02:00")), "bad_time")

    def test_no_data_event(self):
        raw = json.loads(telemetry(0, None, quality="no_data", n_valid=0))
        raw.pop("value"); raw.pop("temperature")
        self.assertIsNone(validate_telemetry(json.dumps(raw), CFG, NOW)["value"])
        # суперечливий no_data зі значенням відхиляється
        self.assertEqual(reason(telemetry(0, 50.0, quality="no_data", n_valid=0)), "inconsistent")


class CommandAndAck(unittest.TestCase):
    def test_new_command_shape(self):
        c = new_command("archive-12", "dehumidify_on", BASE, 30)
        self.assertRegex(c["command_id"], r"^cmd-[0-9a-f]{12}$")
        self.assertEqual((c["issued_at"], c["expires_at"]), ("2026-12-15T12:00:00Z", "2026-12-15T12:00:30Z"))
        with self.assertRaises(ValueError):
            new_command("archive-12", "reboot", BASE, 30)

    def test_ack_validation(self):
        self.assertEqual(validate_ack(ack("cmd-1", 5), CFG, NOW)["status"], "applied")
        for raw, why in [
            (ack("bad id", 5), "bad_command_id"),
            (ack("cmd-1", 5, status="done"), "bad_status"),
            (ack("cmd-1", 5, device_id="x"), "device_mismatch"),
            (ack("cmd-1", 5, actuator="maybe"), "bad_actuator"),
        ]:
            with self.assertRaises(ValidationError) as cm:
                validate_ack(raw, CFG, NOW)
            self.assertEqual(cm.exception.reason, why)

    def test_ack_without_time_uses_receive_time(self):
        o = json.loads(ack("cmd-1", 5, status="rejected", reason="no_time"))
        del o["ack_at"]
        self.assertEqual(validate_ack(json.dumps(o), CFG, NOW)["ack_at"], "2026-12-15T12:00:01Z")


if __name__ == "__main__":
    unittest.main()
