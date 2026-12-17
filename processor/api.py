"""HTTP API та проста панель (лише стандартна бібліотека).

GET /api/devices/<id>/latest          -> 200 остання подія | 200 null (пристрій відомий, подій немає) | 404
GET /api/devices/<id>/events?limit=N  -> до N подій у часовому порядку (1..100, інакше 400)
GET /api/devices/<id>/commands?limit=N-> останні команди зі статусами (applied/unknown/...)
GET /api/devices/<id>/state           -> поточний стан правила, online/offline, статус останньої команди
GET /api/rejected?limit=N             -> журнал відхилених повідомлень з причинами
GET /                                  -> панель
Слухає лише 127.0.0.1 (без автентифікації — це навчальний прототип).
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from processor import Processor

DEVICE_RE = re.compile(r"^/api/devices/([A-Za-z0-9_-]{1,64})/(latest|events|commands|state)$")

PAGE = """<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Вологість архіву — панель</title>
<style>
 body{font-family:system-ui,sans-serif;margin:0;background:#f4f6f8;color:#1c2733}
 main{max-width:860px;margin:0 auto;padding:16px}
 h1{font-size:20px;margin:0 0 12px}
 .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
 .card{background:#fff;border-radius:10px;padding:14px;box-shadow:0 1px 3px #0002}
 .big{font-size:40px;font-weight:700}
 .tag{display:inline-block;padding:2px 8px;border-radius:99px;font-size:12px;background:#e3e8ee}
 .ok{background:#d6f3df}.bad{background:#fbd9d9}.warn{background:#fff0c2}
 table{width:100%;border-collapse:collapse;font-size:13px}
 td,th{padding:4px 6px;border-bottom:1px solid #e6eaef;text-align:left}
 .muted{color:#5b6b7b;font-size:12px}
</style></head><body><main>
<h1>Вологість архіву <span class="muted" id="dev"></span></h1>
<div class="grid">
 <div class="card"><div class="muted">Вологість (медіана 3 × DHT22)</div>
  <div class="big"><span id="val">—</span> <span id="unit"></span></div>
  <div class="muted">observed_at: <span id="obs">—</span></div>
  <div class="muted">received_at: <span id="rec">—</span></div>
  <div>джерело: <span class="tag" id="src">—</span> якість: <span class="tag" id="q">—</span></div></div>
 <div class="card"><div class="muted">Осушувач (виконавець)</div>
  <div>бажано: <span class="tag" id="des">—</span> повідомляє пристрій: <span class="tag" id="rep">—</span></div>
  <div class="muted" style="margin-top:8px">Остання команда</div>
  <div><span id="cmd">—</span> <span class="tag" id="cst">—</span></div>
  <div class="muted" id="cdetail"></div></div>
 <div class="card"><div class="muted">Правило</div>
  <div id="rule">—</div>
  <div style="margin-top:8px">зв'язок: <span class="tag" id="online">—</span>
   <span class="muted" id="age"></span></div></div>
</div>
<div class="card" style="margin-top:12px"><div class="muted">Історія (останні 20 подій)</div>
<table><thead><tr><th>observed_at</th><th>%RH</th><th>якість</th><th>датч.</th><th>актуатор</th></tr></thead>
<tbody id="hist"></tbody></table></div>
<div class="card" style="margin-top:12px"><div class="muted">Останні команди</div>
<table><thead><tr><th>issued_at</th><th>command_id</th><th>дія</th><th>статус</th></tr></thead>
<tbody id="cmds"></tbody></table></div>
</main>
<script>
const DEV = location.hash.slice(1) || "archive-12";
const $ = id => document.getElementById(id);
const set = (id, t, cls) => { const e = $(id); e.textContent = t; if (cls !== undefined) e.className = "tag " + cls; };
function row(tb, cells){ const tr = document.createElement("tr");
  cells.forEach(c => { const td = document.createElement("td"); td.textContent = c; tr.appendChild(td); });
  tb.appendChild(tr); }
async function j(u){ const r = await fetch(u); return r.json(); }
async function refresh(){
  try{
    const [st, last, ev, cm] = await Promise.all([
      j(`/api/devices/${DEV}/state`), j(`/api/devices/${DEV}/latest`),
      j(`/api/devices/${DEV}/events?limit=20`), j(`/api/devices/${DEV}/commands?limit=8`)]);
    $("dev").textContent = DEV;
    if (last){ $("val").textContent = last.value.toFixed(1); $("unit").textContent = last.unit;
      $("obs").textContent = last.observed_at; $("rec").textContent = last.received_at;
      set("src", last.source + (last.source === "simulated" ? " (модель)" : ""), last.source === "sensor" ? "ok" : "warn");
      set("q", last.quality, last.quality === "ok" ? "ok" : "warn"); }
    set("des", st.rule.desired_actuator.toUpperCase(), "");
    set("rep", (st.reported_actuator || "—").toUpperCase(), st.reported_actuator === st.rule.desired_actuator ? "ok" : "warn");
    const lc = st.last_command;
    if (lc){ $("cmd").textContent = lc.action + " · " + lc.command_id;
      const s = lc.status === "unknown" ? "невідомо (немає ACK)" : lc.status;
      set("cst", s, lc.status === "applied" ? "ok" : (lc.status === "sent" || lc.status === "created" ? "warn" : "bad"));
      $("cdetail").textContent = lc.ack_at ? "ACK: " + lc.ack_at + (lc.late_ack ? " (пізній)" : "") : "очікується до " + lc.expires_at; }
    $("rule").textContent = `старт: >${st.rule.thresholds.start_above}% безперервно ${st.rule.hold_s} с `
      + `(зараз ${st.rule.high_for_s ?? 0} с); стоп: <${st.rule.thresholds.stop_below}% ×2 `
      + `(зараз ${st.rule.low_count})`;
    set("online", st.online ? "online" : "offline", st.online ? "ok" : "bad");
    $("age").textContent = st.data_age_s === null ? "" : "вік даних " + st.data_age_s + " с"
      + (st.clock_lag_s > 30 ? ", годинник вузла відстає на " + st.clock_lag_s + " с" : "");
    const h = $("hist"); h.replaceChildren();
    ev.slice().reverse().forEach(e => row(h, [e.observed_at, e.value.toFixed(1), e.quality, e.n_valid + "/3", e.actuator]));
    const c = $("cmds"); c.replaceChildren();
    cm.forEach(x => row(c, [x.issued_at, x.command_id, x.action, x.status === "unknown" ? "unknown (невідомо)" : x.status]));
  }catch(e){ set("online", "API недоступний", "bad"); }
}
refresh(); setInterval(refresh, 5000);
</script></body></html>
"""


def make_server(proc: Processor, host: str, port: int) -> ThreadingHTTPServer:
    cfg = proc.cfg

    class Handler(BaseHTTPRequestHandler):
        server_version = "ArchiveAPI/1.0"

        def log_message(self, fmt, *args):  # тихий журнал
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _limit(self, qs: dict, default: int = 30) -> int | None:
            if "limit" not in qs:
                return default
            v = qs["limit"][0]
            if not v.isdigit() or not 1 <= int(v) <= 100:
                return None
            return int(v)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path in ("/", "/index.html"):
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if url.path == "/api/rejected":
                lim = self._limit(qs)
                if lim is None:
                    return self._json(400, {"error": "limit must be an integer 1..100"})
                return self._json(200, proc.store.rejected(lim))
            m = DEVICE_RE.match(url.path)
            if not m:
                return self._json(404, {"error": "not found"})
            dev, what = m.groups()
            if dev != cfg.device_id:
                return self._json(404, {"error": "unknown device"})
            if what == "latest":
                return self._json(200, proc.store.last_event(dev))  # null, якщо подій ще немає
            if what == "state":
                return self._json(200, proc.state_view())
            lim = self._limit(qs)
            if lim is None:
                return self._json(400, {"error": "limit must be an integer 1..100"})
            if what == "events":
                return self._json(200, proc.store.events(dev, lim))
            return self._json(200, proc.store.commands(dev, lim))

    return ThreadingHTTPServer((host, port), Handler)