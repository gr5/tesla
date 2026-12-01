# tes_web.py
#
# Self-contained webserver for tes.py (tes v15).
#
# It hosts:
#   GET  /      -> the single-file HTML/JS/CSS status page
#   GET  /data  -> JSON powerwall data (uses the existing shared pypowerwall object)
#   POST /data  -> accepts a command/JSON payload for future control use AND
#                  returns the same powerwall JSON data as GET /data
#
# The existing tes.py loop keeps the pypowerwall object's cache fresh; this
# server deliberately does NOT create its own polling loop or its own
# pypowerwall instance.

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlparse

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
WEB_HOST = "0.0.0.0"   # all interfaces on the SBC
WEB_PORT = 8080           # http://<sbc-ip>/  (change to e.g. 8080 if not run as root)

# ---------------------------------------------------------------------------
# The single-file HTML page (HTML + CSS + JS)
# ---------------------------------------------------------------------------
HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Powerwall Status</title>
<style>
  :root {
    --green: #30a060;
    --red: #c06060;
    --bg: #000000;
    --fg: #e8e8e8;
    --muted: #9a9a9a;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; }
  body {
    background: var(--bg);
    color: var(--fg);
    font-family: "Segoe UI", Arial, Helvetica, sans-serif;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 1.2em;
    padding: 1em;
    text-align: center;
  }
  .label {
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: .18em;
    font-size: clamp(10px, 1.4vw, 20px);
    margin-bottom: .15em;
  }
  /* Sizes keep the requested 4:2:1 ratio (status = 2x battery = 4x metrics) */
  .status {
    font-size: clamp(60px, 16vw, 220px);
    font-weight: 800;
    line-height: 1.05;
    word-break: break-word;
  }
  .status.green { color: var(--green); }
  .status.red   { color: var(--red); }
  .status.error { font-size: clamp(30px, 8vw, 110px); }
  .battery {
    font-size: clamp(30px, 8vw, 110px);
    font-weight: 800;
    line-height: 1.05;
    color: #ffffff;
  }
  .metrics {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 1.5em 4vw;
  }
  .metric {
    font-size: clamp(15px, 4vw, 55px);
    font-weight: 700;
    line-height: 1.05;
    color: #ffffff;
  }
  .metric .label {
    font-size: clamp(9px, 1vw, 16px);
    margin-bottom: .2em;
  }
  .freq-note {
    white-space: nowrap;
  }
  .controls {
    margin-top: .5em;
    display: flex;
    align-items: center;
    gap: .8em;
  }
  button {
    background: #111111;
    color: #eeeeee;
    border: 1px solid #3a3a3a;
    padding: .55em 1.2em;
    font-size: 1em;
    border-radius: 8px;
    cursor: pointer;
  }
  button:hover  { background: #1d1d1d; border-color: #555555; }
  button:active { background: #2a2a2a; }
  button:disabled { opacity: .5; cursor: default; }
  .age {
    color: var(--muted);
    font-size: .95em;
    min-width: 7em;
    text-align: left;
  }
  .timestamp {
    color: #5f5f5f;
    font-size: .8em;
    margin-top: .4em;
  }
</style>
</head>
<body>

  <div>
    <div class="label">Grid Status</div>
    <div id="grid_status" class="status green">--</div>
  </div>

  <div>
    <div class="label">Powerwall Battery Level</div>
    <div id="battery" class="battery">--%</div>
  </div>

  <div class="metrics">
    <div class="metric">
      <div class="label">Solar</div>
      <div id="solar">-- kW</div>
    </div>
    <div class="metric">
      <div class="label">House Consumption</div>
      <div id="home">-- kW</div>
    </div>
    <div class="metric">
      <div class="label">Frequency<br><span class="freq-note">(above 61Hz blocks solar. If bat full)</span></div>
      <div id="frequency">-- Hz</div>
    </div>
  </div>

  <div class="controls">
    <button id="refresh_btn" type="button">Refresh</button>
    <span id="age" class="age">--</span>
  </div>

  <div id="timestamp" class="timestamp"></div>

<script>
(function() {
  "use strict";

  var gridStatusEl = document.getElementById("grid_status");
  var batteryEl = document.getElementById("battery");
  var solarEl = document.getElementById("solar");
  var homeEl = document.getElementById("home");
  var frequencyEl = document.getElementById("frequency");
  var ageEl = document.getElementById("age");
  var timestampEl = document.getElementById("timestamp");
  var refreshBtn = document.getElementById("refresh_btn");

  var lastFetch = 0;
  var POLL_MS = 60000;   // normally poll once per minute

  function fmt(value, decimals) {
    var n = Number(value);
    if (value === null || value === undefined || isNaN(n)) return "--";
    return n.toFixed(decimals);
  }

  function setGridStatus(status) {
    var s = String(status || "--").toUpperCase();
    gridStatusEl.classList.remove("green", "red", "error");
    if (s === "ERROR") {
      gridStatusEl.textContent = "Communication Error";
      gridStatusEl.classList.add("red", "error");
    } else {
      gridStatusEl.textContent = status || "--";
      gridStatusEl.classList.add((s === "DOWN") ? "red" : "green");
    }
  }

  function formatTimestamp(iso) {
    if (!iso) return "";
    var s = String(iso).replace("T", " ").replace(/[-+]\d{2}:\d{2}\s*$/, "");
    return "as of " + s;
  }

  function update(data) {
    setGridStatus(data.grid_status);
    batteryEl.textContent = fmt(data.battery_level, 0) + "%";
    solarEl.textContent = fmt(data.solar_kw, 2) + " kW";
    homeEl.textContent = fmt(data.home_kw, 2) + " kW";
    frequencyEl.textContent = fmt(data.frequency_hz, 2) + " Hz";
    timestampEl.textContent = formatTimestamp(data.timestamp);
  }

  function refresh() {
    refreshBtn.disabled = true;
    fetch("/data", {cache: "no-store"})
      .then(function(resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function(data) {
        if (data && data.error) throw new Error(data.error);
        update(data || {});
        lastFetch = Date.now();
        ageEl.textContent = "0s ago";
      })
      .catch(function(err) {
        setGridStatus("ERROR");
        ageEl.textContent = "update failed";
        timestampEl.textContent = err ? err.message : "";
      })
      .finally(function() {
        refreshBtn.disabled = false;
      });
  }

  refreshBtn.addEventListener("click", refresh);

  // Update the "seconds since last polled" readout every second.
  setInterval(function() {
    if (lastFetch > 0) {
      ageEl.textContent = Math.floor((Date.now() - lastFetch) / 1000) + "s ago";
    }
  }, 1000);

  // Normal polling: once per minute.
  setInterval(refresh, POLL_MS);

  refresh();
})();
</script>
</body>
</html>
"""


class _ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


# Serialize access to the pypowerwall object.  The main tes.py loop also uses
# the same object; pypowerwall caches internally so brief contention is harmless.
_PW_LOCK = threading.Lock()


def _now_iso():
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _get_powerwall_data(pw_getter, grid_status_override=None):
    """Return a JSON-ready dict from the shared pypowerwall object.

    grid_status_override is used only by the -t1 test option to make the web
    page show a DOWN grid without changing the real Powerwall state.
    """
    pw = pw_getter()
    if not pw:
        return {"error": "powerwall not connected", "timestamp": _now_iso()}

    with _PW_LOCK:
        try:
            if not pw.is_connected():
                return {"error": "powerwall not connected", "timestamp": _now_iso()}

            status = pw.grid_status()
            if grid_status_override is not None:
                status = grid_status_override
            grid = _to_float(pw.grid())
            solar = _to_float(pw.solar())
            home = _to_float(pw.home())
            level = _to_float(pw.level())

            # Frequency is only available from the verbose battery payload.
            freq = None
            try:
                a = pw.battery(verbose=True)
                if isinstance(a, dict) and "frequency" in a:
                    freq = _to_float(a["frequency"])
            except Exception:
                freq = None

            return {
                "grid_status": str(status) if status is not None else "UNKNOWN",
                "battery_level": round(level, 1) if level is not None else None,
                "solar_kw": round(solar / 1000.0, 2) if solar is not None else None,
                "home_kw": round(home / 1000.0, 2) if home is not None else None,
                "grid_kw": round(grid / 1000.0, 2) if grid is not None else None,
                "frequency_hz": round(freq, 2) if freq is not None else None,
                "timestamp": _now_iso(),
            }
        except Exception as exc:
            return {"error": str(exc), "timestamp": _now_iso()}


def _parse_command(raw, content_type):
    """Parse a POSTed command body (JSON or form-encoded)."""
    if not raw:
        return {}
    text = raw.decode("utf-8", "replace")
    if "application/json" in (content_type or "").lower():
        try:
            return json.loads(text)
        except ValueError:
            return {"raw": text, "parse_error": True}
    return {k: (v[0] if len(v) == 1 else v) for k, v in parse_qs(text).items()}


def _make_handler(pw_getter, command_callback, grid_status_override=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TeslaWeb/1.0"

        def log_message(self, fmt, *args):
            # Keep the existing console output clean; suppress per-request logs.
            pass

        def _send_body(self, body, content_type, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html, status=200):
            self._send_body(html.encode("utf-8"), "text/html; charset=utf-8", status)

        def _send_json(self, obj, status=200):
            body = json.dumps(obj, indent=2).encode("utf-8")
            self._send_body(body, "application/json; charset=utf-8", status)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send_html(HTML_PAGE)
            elif path in ("/data", "/data/"):
                self._send_json(_get_powerwall_data(pw_getter, grid_status_override))
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                self._send_json({"error": "not found"}, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path not in ("/data", "/data/"):
                self._send_json({"error": "not found"}, 404)
                return

            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(length) if length > 0 else b""
            cmd = _parse_command(raw, self.headers.get("Content-Type", ""))

            result = {
                "received": True,
                "timestamp": _now_iso(),
                "command": cmd,
            }

            if command_callback:
                try:
                    extra = command_callback(cmd)
                    if isinstance(extra, dict):
                        result.update(extra)
                except Exception as exc:
                    result["callback_error"] = str(exc)

            # POST also returns the same data GET would, as requested.
            result["data"] = _get_powerwall_data(pw_getter, grid_status_override)
            self._send_json(result)

    return Handler


def start_web_server(pw_getter, command_callback=None,
                     port=WEB_PORT, host=WEB_HOST,
                     grid_status_override=None):
    """Start the webserver in a daemon thread and return the server object.

    Returns None if the port could not be bound (for example, port 80 without
    root privileges).  A bind failure is deliberately non-fatal so the existing
    tes.py loop continues to run.
    """
    handler = _make_handler(pw_getter, command_callback, grid_status_override)
    try:
        httpd = _ThreadingHTTPServer((host, port), handler)
    except OSError as exc:
        print("tes_web: unable to bind %s:%s (%s). Webserver NOT started." % (host, port, exc))
        return None

    t = threading.Thread(target=httpd.serve_forever, name="tes-web", daemon=True)
    t.start()
    shown_host = host if host not in ("0.0.0.0", "::") else "<sbc-ip>"
    print("tes_web: webserver started at http://%s:%s/" % (shown_host, port))
    return httpd
