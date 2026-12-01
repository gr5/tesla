# tes_web.py
#
# Self-contained webserver for tes.py.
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

# Populated by start_web_server() from tes.py so tes_web's own console output
# honors the same quiet_mode flag.
_QUIET = False
_TES_VERSION = "tes v?"


def _set_quiet(quiet):
    global _QUIET
    _QUIET = bool(quiet)


def _set_version(version):
    global _TES_VERSION
    if version is not None:
        _TES_VERSION = str(version)


def _debug_print(*args, **kwargs):
    if not _QUIET:
        print(*args, **kwargs)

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
  .powerwall-banner {
    color: var(--red);
    font-size: clamp(13px, 1.6vw, 24px);
    font-weight: 600;
    letter-spacing: .04em;
    margin-bottom: .4em;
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
  .version {
    color: #7f7f7f;
    font-size: .75em;
    margin-top: .2em;
  }
  .error-detail {
    color: #e0a0a0;
    font-size: .85em;
    max-width: 90vw;
    white-space: pre-wrap;
    margin-top: .5em;
    text-align: left;
  }
</style>
</head>
<body>

  <div id="powerwall_banner" class="powerwall-banner" style="display:none;">powerwall not responding temporarily</div>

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
  <div id="tes_version" class="version">Version: __TES_VERSION__</div>
  <div id="error_detail" class="error-detail" style="display:none;"></div>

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
  var versionEl = document.getElementById("tes_version");
  var errorDetailEl = document.getElementById("error_detail");
  var powerwallBannerEl = document.getElementById("powerwall_banner");
  var refreshBtn = document.getElementById("refresh_btn");

  var lastFetch = 0;
  var POLL_MS = 60000;   // normally poll once per minute

  function fmt(value, decimals) {
    var n = Number(value);
    if (value === null || value === undefined || isNaN(n)) return "--";
    return n.toFixed(decimals);
  }

  // Most recently seen good values.  When the Powerwall stops responding,
  // the page keeps showing these instead of flipping every value to "--".
  var lastGood = {
    grid_status: null,
    battery_level: null,
    solar_kw: null,
    home_kw: null,
    frequency_hz: null,
    timestamp: null
  };

  function setPowerwallBanner(show) {
    if (powerwallBannerEl) {
      powerwallBannerEl.style.display = show ? "block" : "none";
    }
  }

  function isPowerwallUnavailable(data) {
    if (!data) return false;
    return data.error_type === "powerwall_not_connected" ||
           data.error_type === "is_connected_exception" ||
           data.error_type === "no_powerwall_object";
  }

  function rememberData(data) {
    if (!data) return;
    var gotSensor = false;

    if (data.grid_status && String(data.grid_status).toUpperCase() !== "UNKNOWN") {
      lastGood.grid_status = String(data.grid_status).toUpperCase();
      gotSensor = true;
    }

    var numericSensors = ["battery_level", "solar_kw", "home_kw", "frequency_hz"];
    for (var i = 0; i < numericSensors.length; i++) {
      var key = numericSensors[i];
      var value = data[key];
      if (value !== null && value !== undefined && !isNaN(Number(value))) {
        lastGood[key] = Number(value);
        gotSensor = true;
      }
    }

    if (gotSensor && data.timestamp) {
      lastGood.timestamp = data.timestamp;
    }
  }

  function renderLastGood() {
    setGridStatus(lastGood.grid_status || "--");
    batteryEl.textContent = fmt(lastGood.battery_level, 0) + "%";
    solarEl.textContent = fmt(lastGood.solar_kw, 2) + " kW";
    homeEl.textContent = fmt(lastGood.home_kw, 2) + " kW";
    frequencyEl.textContent = fmt(lastGood.frequency_hz, 2) + " Hz";
    timestampEl.textContent = formatTimestamp(lastGood.timestamp);
  }

  function setGridStatus(status) {
    var s = String(status || "--").toUpperCase();
    gridStatusEl.classList.remove("green", "red", "error");
    gridStatusEl.textContent = status || "--";
    gridStatusEl.classList.add((s === "DOWN") ? "red" : "green");
  }

  function formatTimestamp(iso) {
    if (!iso) return "";
    var s = String(iso).replace("T", " ").replace(/[-+]\d{2}:\d{2}\s*$/, "");
    return "as of " + s;
  }

  function formatErrors(errors) {
    if (!errors || !errors.length) return "";
    return errors.map(function(e) {
      return (e.sensor || "powerwall") + ": " +
             (e.error_type || e.type || "error") + " - " +
             (e.message || e.error || "");
    }).join("\n");
  }

  function showError(data, fallback) {
    var text = "";
    if (data) {
      text = data.error_detail || data.error || "";
      var details = formatErrors(data.errors);
      if (details) {
        text += (text ? "\n" : "") + details;
      }
    }
    if (!text && fallback) text = fallback;
    if (errorDetailEl) {
      if (text) {
        errorDetailEl.style.display = "block";
        errorDetailEl.textContent = text;
      } else {
        errorDetailEl.style.display = "none";
        errorDetailEl.textContent = "";
      }
    }
  }

  function update(data) {
    data = data || {};
    if (versionEl) {
      versionEl.textContent = data.tes_version ? ("Version: " + data.tes_version) : (versionEl.textContent || "");
    }

    rememberData(data);
    setPowerwallBanner(isPowerwallUnavailable(data));
    renderLastGood();

    // Keep the detailed error panel at the bottom for sensor-level issues;
    // connection-level issues are shown by the banner above Grid Status.
    showError(isPowerwallUnavailable(data) ? null : data, null);
  }

  function refresh() {
    refreshBtn.disabled = true;
    fetch("/data", {cache: "no-store"})
      .then(function(resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function(data) {
        update(data || {});
        lastFetch = Date.now();
        ageEl.textContent = "0s ago";
      })
      .catch(function(err) {
        setPowerwallBanner(true);
        renderLastGood();
        ageEl.textContent = "update failed";
        if (!lastGood.timestamp) {
          timestampEl.textContent = err ? err.message : "";
        }
        showError(null, err ? err.message : "");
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


def _powerwall_result(**values):
    """Build the standard JSON packet shared by every /data response."""
    result = {
        "ok": True,
        "error": None,
        "error_type": None,
        "error_detail": None,
        "errors": [],
        "tes_version": _TES_VERSION,
        "timestamp": _now_iso(),
    }
    result.update(values)
    return result


def _powerwall_error(error, error_type="error", error_detail=None, errors=None):
    """Build a detailed failure packet for the web page."""
    return _powerwall_result(
        ok=False,
        error=error,
        error_type=error_type,
        error_detail=error_detail,
        errors=errors or [],
    )


def _get_powerwall_data(pw_getter, grid_status_override=None,
                        force_not_connected=False):
    """Return a JSON-ready dict from the shared pypowerwall object.

    grid_status_override is used only by the -t1 test option to make the web
    page show a DOWN grid without changing the real Powerwall state.

    force_not_connected is used only by the -t2 test option to make the web
    page behave exactly as if pw.is_connected() returned False.

    On failure the JSON packet includes:
      * ok / error / error_type          - top-level failure summary
      * error_detail                      - human-readable detail
      * errors[]                          - per-sensor failure detail
    so the web page can show exactly what failed instead of a generic message.
    """
    if force_not_connected:
        return _powerwall_error(
            "Powerwall is not connected",
            "powerwall_not_connected",
            "pw.is_connected() returned False. tes.py should request a new session on its next loop.",
        )

    try:
        pw = pw_getter()
    except Exception as exc:
        return _powerwall_error(
            "Unable to access the shared pypowerwall object",
            "pw_getter_exception",
            "%s: %s" % (type(exc).__name__, exc),
        )

    if not pw:
        return _powerwall_error(
            "Powerwall object has not been created yet",
            "no_powerwall_object",
            "pw_getter() returned %r. tes.py will create the object during the next loop." % (pw,),
        )

    with _PW_LOCK:
        # 1) Connection/session check
        try:
            connected = pw.is_connected()
        except Exception as exc:
            return _powerwall_error(
                "Powerwall connection check raised an exception",
                "is_connected_exception",
                "%s: %s" % (type(exc).__name__, exc),
            )
        if not connected:
            return _powerwall_error(
                "Powerwall is not connected",
                "powerwall_not_connected",
                "pw.is_connected() returned False. tes.py should request a new session on its next loop.",
            )

        # 2) Read each sensor independently so a single failed call still
        #    leaves the rest of the packet populated with partial data.
        sensor_errors = []

        def _read_sensor(name, func, converter=None):
            try:
                value = func()
            except Exception as exc:
                sensor_errors.append({
                    "sensor": name,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                })
                return None
            if value is None:
                sensor_errors.append({
                    "sensor": name,
                    "error_type": "NoResponse",
                    "message": "Powerwall API call returned no data",
                })
                return None
            if converter is not None:
                try:
                    return converter(value)
                except Exception as exc:
                    sensor_errors.append({
                        "sensor": name,
                        "error_type": type(exc).__name__,
                        "message": "Could not convert %r: %s" % (value, exc),
                    })
                    return None
            return value

        status = _read_sensor("grid_status", pw.grid_status)
        if grid_status_override is not None:
            status = grid_status_override
        grid = _read_sensor("grid", pw.grid, float)
        solar = _read_sensor("solar", pw.solar, float)
        home = _read_sensor("home", pw.home, float)
        level = _read_sensor("level", pw.level, float)

        # Frequency is only available from the verbose battery payload.
        freq = None
        battery_verbose = _read_sensor("battery_verbose", lambda: pw.battery(verbose=True))
        if isinstance(battery_verbose, dict) and "frequency" in battery_verbose:
            freq = _to_float(battery_verbose["frequency"])
        elif battery_verbose is not None:
            sensor_errors.append({
                "sensor": "battery_verbose",
                "error_type": "MissingFrequency",
                "message": "battery(verbose=True) payload did not include a 'frequency' field",
            })

        result = _powerwall_result(
            grid_status=str(status) if status is not None else "UNKNOWN",
            battery_level=round(level, 1) if level is not None else None,
            solar_kw=round(solar / 1000.0, 2) if solar is not None else None,
            home_kw=round(home / 1000.0, 2) if home is not None else None,
            grid_kw=round(grid / 1000.0, 2) if grid is not None else None,
            frequency_hz=round(freq, 2) if freq is not None else None,
        )

        if sensor_errors:
            result["ok"] = False
            result["error"] = "Partial powerwall data (%d sensor call(s) failed)" % len(sensor_errors)
            result["error_type"] = "sensor_failure"
            result["error_detail"] = "; ".join(
                "%s: %s - %s" % (e["sensor"], e["error_type"], e["message"])
                for e in sensor_errors
            )
            result["errors"] = sensor_errors

        return result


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


def _make_handler(pw_getter, command_callback, grid_status_override=None,
                  force_not_connected=False):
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
                self._send_html(HTML_PAGE.replace("__TES_VERSION__", _TES_VERSION))
            elif path in ("/data", "/data/"):
                self._send_json(_get_powerwall_data(
                    pw_getter, grid_status_override, force_not_connected))
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                self._send_json({
                    "ok": False,
                    "error": "not found",
                    "error_type": "not_found",
                    "error_detail": "The requested path is not available on the Tesla web server.",
                    "tes_version": _TES_VERSION,
                    "timestamp": _now_iso(),
                }, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path not in ("/data", "/data/"):
                self._send_json({
                    "ok": False,
                    "error": "not found",
                    "error_type": "not_found",
                    "error_detail": "The requested path is not available on the Tesla web server.",
                    "tes_version": _TES_VERSION,
                    "timestamp": _now_iso(),
                }, 404)
                return

            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(length) if length > 0 else b""
            cmd = _parse_command(raw, self.headers.get("Content-Type", ""))

            result = {
                "received": True,
                "tes_version": _TES_VERSION,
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
            result["data"] = _get_powerwall_data(
                pw_getter, grid_status_override, force_not_connected)
            self._send_json(result)

    return Handler


def start_web_server(pw_getter, command_callback=None,
                     port=WEB_PORT, host=WEB_HOST,
                     grid_status_override=None,
                     force_not_connected=False,
                     quiet=False, version=None):
    """Start the webserver in a daemon thread and return the server object.

    force_not_connected = if True, /data reports pw.is_connected() == False
                           for the -t2 display test
    quiet           = if True, suppress tes_web console print() output
    version         = optional tes_version string to display in the web page

    Returns None if the port could not be bound (for example, port 80 without
    root privileges).  A bind failure is deliberately non-fatal so the existing
    tes.py loop continues to run.
    """
    _set_quiet(quiet)
    _set_version(version)

    handler = _make_handler(pw_getter, command_callback,
                            grid_status_override, force_not_connected)
    try:
        httpd = _ThreadingHTTPServer((host, port), handler)
    except OSError as exc:
        _debug_print("tes_web: unable to bind %s:%s (%s). Webserver NOT started." % (host, port, exc))
        return None

    t = threading.Thread(target=httpd.serve_forever, name="tes-web", daemon=True)
    t.start()
    shown_host = host if host not in ("0.0.0.0", "::") else "<sbc-ip>"
    _debug_print("tes_web: webserver started at http://%s:%s/" % (shown_host, port))
    return httpd
