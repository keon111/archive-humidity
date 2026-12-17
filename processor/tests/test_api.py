"""Тести HTTP API (реальний сервер на вільному порту 127.0.0.1)."""
import json
import threading
import unittest
import urllib.error
import urllib.request

import helpers
from api import make_server
from helpers import DEV, Rig


def get(port, path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rig = Rig()
        cls.srv = make_server(cls.rig.proc, "127.0.0.1", 0)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_1_latest_is_null_for_known_device_without_events(self):
        code, _, body = get(self.port, f"/api/devices/{DEV}/latest")
        self.assertEqual((code, json.loads(body)), (200, None))

    def test_2_unknown_device_and_route_are_404(self):
        self.assertEqual(get(self.port, "/api/devices/cold-07/latest")[0], 404)
        self.assertEqual(get(self.port, "/api/nothing")[0], 404)
        self.assertEqual(get(self.port, f"/api/devices/{DEV}/secrets")[0], 404)

    def test_3_data_endpoints(self):
        self.rig.feed([70.0] * 12)
        code, _, body = get(self.port, f"/api/devices/{DEV}/latest")
        last = json.loads(body)
        self.assertEqual((code, last["value"], last["unit"], last["source"]), (200, 70.0, "%", "simulated"))
        self.assertIn("observed_at", last)
        self.assertIn("received_at", last)
        events = json.loads(get(self.port, f"/api/devices/{DEV}/events?limit=5")[2])
        self.assertEqual(len(events), 5)
        self.assertEqual([e["observed_at"] for e in events], sorted(e["observed_at"] for e in events))
        state = json.loads(get(self.port, f"/api/devices/{DEV}/state")[2])
        self.assertEqual(state["rule"]["thresholds"], {"start_above": 65.0, "stop_below": 55.0})
        self.assertEqual(json.loads(get(self.port, f"/api/devices/{DEV}/commands")[2]), [])

    def test_4_limit_validation(self):
        for bad in ("0", "101", "abc", "-1", "5.5"):
            self.assertEqual(get(self.port, f"/api/devices/{DEV}/events?limit={bad}")[0], 400, bad)
        self.assertEqual(get(self.port, f"/api/devices/{DEV}/events?limit=100")[0], 200)

    def test_5_sql_injection_attempt_is_inert(self):
        code, _, _ = get(self.port, f"/api/devices/{DEV}%27%3B%20DROP%20TABLE%20events%3B--/latest")
        self.assertEqual(code, 404)
        self.assertEqual(self.rig.store.count_events(DEV), 12)

    def test_6_dashboard_and_rejected_log(self):
        code, ctype, body = get(self.port, "/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("Вологість архіву".encode(), body)
        self.rig.proc.handle_telemetry("garbage", now=helpers.at(5))
        rej = json.loads(get(self.port, "/api/rejected?limit=3")[2])
        self.assertEqual(rej[0]["reason"], "bad_json")


if __name__ == "__main__":
    unittest.main()
