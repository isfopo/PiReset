"""
PiReset - Raspberry Pi Pico W firmware
Remote power controller for a Raspberry Pi 5 server, with graceful restart.

The Pi 5 runs NO extra software and has no data link to this device. Two
hardware channels give two levels of control:

  ch1 RELAY (Build B only): interrupts the 5V USB-C line (hard cut).
  ch2 BUTTON (both builds): bridges the Pi 5's J2 "external power button"
       pads, emulating the onboard power button -> clean shutdown, wake,
       and PMIC-level force-off (works even when the OS is frozen).

WIRING (see ../DESIGN.md):
  Build B (full):
    USB-C input half VBUS (always hot) -> Pico VSYS (pin 39), relay ch1
      COM + coil supply; relay ch1 NC -> USB-C output half VBUS (to Pi 5)
    relay ch2 NO contacts -> the two J2 pads on the Pi 5 (order irrelevant)
  Build A (button-only):
    Pico VSYS <- Pi 5 GPIO header 5V pin (pin 2), GND <- header pin 6
    relay ch2 NO contacts -> the two J2 pads (ch1/RELAY_POWER_ENABLED=False)
  Pico GP18 (pin 24) -> relay ch1 IN, GP19 (pin 25) -> relay ch2 IN
  Common ground throughout

FAIL-SAFE PRINCIPLE:
  ch1 coil DE-ENERGIZED = power flows to the server. Any Pico crash, hang
  (WDT reset), reboot or power loss leaves the server running.
  ch2 idle = button not pressed. Nothing happens unless commanded.

GRACEFUL RESTART ("restart"):
  probe sshd -> tap button (clean shutdown) -> wait for sshd to drop ->
  settle -> tap button (power on) -> wait for sshd to return.
  If any step stalls: escalate once to a hard path (relay cut+restore, or
  a 10 s button hold = PMIC force-off, then wake tap). Runs as a state
  machine inside the server loop, so /status stays live throughout.

LIVENESS PROBE:
  TCP connect to PROBE_HOST:PROBE_PORT and read the SSH banner. A banner
  proves sshd's userspace is alive (a kernel-level accept alone would not).
  DNS failure returns "unknown", not "down".
"""

import json
import machine
import network
import socket
import ssl
import time

FW_VERSION = "2.0.0"

try:
    from config import (
        BOOT_TIMEOUT_S,
        BUTTON_ACTIVE_LOW,
        BUTTON_ENABLED,
        BUTTON_HOLD_MS,
        BUTTON_PIN,
        BUTTON_TAP_MS,
        CLOUD_ENABLED,
        CLOUD_HOST,
        CLOUD_TIMEOUT_S,
        CUT_SECS,
        HTTP_PORT,
        MAX_BOOT_ATTEMPTS,
        MIN_CMD_INTERVAL,
        POLL_INTERVAL_S,
        PROBE_HOST,
        PROBE_PORT,
        PROBE_TIMEOUT_S,
        RELAY_ACTIVE_LOW,
        RELAY_PIN,
        RELAY_POWER_ENABLED,
        SETTLE_S,
        SHUTDOWN_TIMEOUT_S,
        TOKEN,
        WDT_TIMEOUT_MS,
        WIFI_PASSWORD,
        WIFI_SSID,
    )
except ImportError:
    # No/broken config: drive both channels to their idle levels (best
    # guess for the common low-trigger module) and blink the LED forever.
    _led = machine.Pin("LED", machine.Pin.OUT)
    machine.Pin(18, machine.Pin.OUT, value=1)
    machine.Pin(19, machine.Pin.OUT, value=1)
    print("PiReset: config.py missing or broken - copy it to the board, then reset")
    while True:
        _led.on()
        time.sleep_ms(120)
        _led.off()
        time.sleep_ms(120)

if not RELAY_POWER_ENABLED and not BUTTON_ENABLED:
    _led = machine.Pin("LED", machine.Pin.OUT)
    print(
        "PiReset: no hardware channel enabled (RELAY_POWER_ENABLED and BUTTON_ENABLED both False)"
    )
    while True:
        _led.on()
        time.sleep_ms(400)
        _led.off()
        time.sleep_ms(400)

# Disable the cloud relay until CLOUD_HOST points at the deployed Worker
# (LAN control and the graceful jobs keep working without it). An empty
# TOKEN (the committed default - the real one is a local secret) disables
# it too: unauthenticated polls would be rejected anyway.
if CLOUD_ENABLED and (not TOKEN or not CLOUD_HOST or "YOURSUBDOMAIN" in CLOUD_HOST):
    CLOUD_ENABLED = False
    print("PiReset: cloud relay disabled (set CLOUD_HOST and TOKEN) - LAN still works")

# Fail closed on an empty token: "" would otherwise match ?tok= and let
# anyone in. A freshly flashed, unconfigured board must refuse to act.
if not TOKEN:
    print("PiReset: TOKEN empty - every command rejected (set one in config.py)")

# --- Output pins (constructed at their idle level in one step) --------------
# ch1: coil DE-ENERGIZED at idle -> NC closed -> server powered.
_COIL_ON = 0 if RELAY_ACTIVE_LOW else 1
_COIL_OFF = 1 if RELAY_ACTIVE_LOW else 0
relay = (
    machine.Pin(RELAY_PIN, machine.Pin.OUT, value=_COIL_OFF)
    if RELAY_POWER_ENABLED
    else None
)

# ch2: coil DE-ENERGIZED at idle -> NO open -> button not pressed.
_BTN_PRESS = 0 if BUTTON_ACTIVE_LOW else 1
_BTN_RELEASE = 1 if BUTTON_ACTIVE_LOW else 0
btn = (
    machine.Pin(BUTTON_PIN, machine.Pin.OUT, value=_BTN_RELEASE)
    if BUTTON_ENABLED
    else None
)

# Hardware watchdog: a hung firmware resets the Pico; GPIOs return to
# inputs, module pull-ups de-energize both coils, server stays ON.
wdt = machine.WDT(timeout=WDT_TIMEOUT_MS)

led = machine.Pin("LED", machine.Pin.OUT)

# --- State -------------------------------------------------------------------
power_on = True  # logical state of the switched supply (ch1)
last_action = "boot"
last_cmd_ms = None  # rate-limit bookkeeping
pending_ack = None  # cloud command id executed, awaiting ack
job = None  # active graceful job (restart/off) state machine


# --- ch1: hard power cut -----------------------------------------------------
def cut_power():
    global power_on, last_action
    if relay is not None:
        relay.value(_COIL_ON)
    power_on = False
    last_action = "cut"


def restore_power():
    global power_on, last_action
    if relay is not None:
        relay.value(_COIL_OFF)
    power_on = True
    last_action = "restore"


def cycle_power(secs):
    """Hard cut for `secs` seconds, then restore. Blocks; feeds the WDT."""
    global last_action
    cut_power()
    for _ in range(int(secs) * 2):
        wdt.feed()
        time.sleep_ms(500)
    restore_power()
    last_action = "cycle %ds" % secs


# --- ch2: power-button emulation --------------------------------------------
def _button_set(pressed):
    if btn is not None:
        btn.value(_BTN_PRESS if pressed else _BTN_RELEASE)


def button_tap():
    """A short button press: clean shutdown (OS alive) / power-on (standby)."""
    _button_set(True)
    time.sleep_ms(BUTTON_TAP_MS)
    _button_set(False)


def button_hold():
    """A long press: PMIC-level force-off. Works even with a frozen OS."""
    _button_set(True)
    for _ in range(BUTTON_HOLD_MS // 500):
        wdt.feed()
        time.sleep_ms(500)
    _button_set(False)


# --- Liveness probe (SSH banner) ----------------------------------------------
_probe_result = None  # (value, ticks_ms) cache; True/False/None(unknown)


def _do_probe():
    if not PROBE_HOST:
        return None
    try:
        addr = socket.getaddrinfo(PROBE_HOST, PROBE_PORT)[0][-1]
    except Exception:
        return None  # DNS failure: unknown, NOT "down"
    try:
        s = socket.socket()
        s.settimeout(PROBE_TIMEOUT_S)
        s.connect(addr)
        try:
            banner = s.recv(64)
        except OSError:
            banner = b""
        s.close()
        return len(banner) > 0  # banner proves sshd userspace is alive
    except Exception:
        return False  # refused/timeout: not answering


def probe_ok():
    """Cached probe (10 s window). True=alive, False=down, None=unknown."""
    global _probe_result
    now = time.ticks_ms()
    if _probe_result is not None and time.ticks_diff(now, _probe_result[1]) < 10_000:
        return _probe_result[0]
    r = _do_probe()
    _probe_result = (r, now)
    return r


# --- Shared command helpers ---------------------------------------------------
def _cmd_allowed():
    now = time.ticks_ms()
    return (
        last_cmd_ms is None
        or time.ticks_diff(now, last_cmd_ms) >= MIN_CMD_INTERVAL * 1000
    )


def _mark_cmd():
    global last_cmd_ms
    last_cmd_ms = time.ticks_ms()


def _clamp_secs(v):
    try:
        return max(3, min(30, int(v)))
    except (TypeError, ValueError):
        return CUT_SECS


def cmd_on():
    global last_action
    if RELAY_POWER_ENABLED:
        restore_power()
    if BUTTON_ENABLED:
        button_tap()  # wake from standby; harmless if up
    last_action = "on"


def _do_off(hard):
    """off: graceful (button) by default, hard (relay) with hard=True.
    Returns (err, label)."""
    if hard:
        if not RELAY_POWER_ENABLED:
            return "hard off needs the relay channel", None
        cut_power()
        return None, "off (hard)"
    if BUTTON_ENABLED:
        start_off()
        return None, "off (graceful)"
    if RELAY_POWER_ENABLED:
        cut_power()
        return None, "off (hard)"
    return "no channel configured", None


def _do_cycle(secs_raw):
    if not RELAY_POWER_ENABLED:
        return "no relay channel; use restart", None
    return None, _clamp_secs(secs_raw)


def _do_restart(secs_raw):
    """restart: graceful when the button channel exists, else hard cycle."""
    if BUTTON_ENABLED:
        start_restart()
        return None, None
    if RELAY_POWER_ENABLED:
        return None, _clamp_secs(secs_raw)
    return "no channel configured", None


# --- Graceful job state machine -----------------------------------------------
def _elapsed_ms(j):
    return time.ticks_diff(time.ticks_ms(), j["t0"])


def job_summary():
    if job is None:
        return None
    return {
        "kind": job["kind"],
        "stage": job["stage"],
        "elapsed_s": _elapsed_ms(job) // 1000,
        "boots": job["boots"],
    }


def start_restart():
    global job, last_action
    job = {
        "kind": "restart",
        "stage": "probe_start",
        "t0": time.ticks_ms(),
        "boots": 0,
        "escalated": False,
    }
    last_action = "restart: starting"


def start_off():
    global job, last_action
    job = {
        "kind": "off",
        "stage": "probe_start",
        "t0": time.ticks_ms(),
        "boots": 0,
        "escalated": False,
    }
    last_action = "off: starting"


def _escalate_restart():
    global job, last_action
    j = job
    last_action = "restart: escalating (hard)"
    if RELAY_POWER_ENABLED:
        cycle_power(CUT_SECS)  # blocking; Pi auto-boots on restore
        j["boots"] += 1
        j["escalated"] = True
        j["stage"] = "boot_wait"
        j["t0"] = time.ticks_ms()
    elif BUTTON_ENABLED:
        button_hold()  # PMIC force-off, then wake tap
        j["escalated"] = True
        j["stage"] = "tap_wake"
    else:
        last_action = "restart: FAILED (no channel)"
        job = None


def _escalate_off():
    global job, last_action
    j = job
    if RELAY_POWER_ENABLED:
        cut_power()
        last_action = "off: ok (hard cut)"
        job = None
    elif BUTTON_ENABLED:
        last_action = "off: forcing off"
        button_hold()
        j["escalated"] = True
        j["stage"] = "off_confirm"
        j["t0"] = time.ticks_ms()
    else:
        last_action = "off: FAILED (no channel)"
        job = None


def job_tick():
    """Advance the graceful job by one step. Call from the server loop."""
    global job, last_action
    if job is None:
        return
    j = job
    st = j["stage"]

    if st == "probe_start":
        # A confirmed-down server needs no shutdown request; restart goes
        # straight to the wake path. "unknown" takes the graceful path so a
        # Pico DNS hiccup can never hard-cycle a healthy server.
        p = probe_ok()
        if j["kind"] == "restart" and p is False:
            _escalate_restart()
        else:
            j["stage"] = "tap_shutdown"
        return

    if st == "tap_shutdown":
        last_action = j["kind"] + ": requesting shutdown"
        button_tap()
        j["stage"] = "shutdown_wait"
        j["t0"] = time.ticks_ms()
        return

    if st == "shutdown_wait":
        p = probe_ok()
        if p is False:  # sshd gone: shutdown confirmed
            if j["kind"] == "off":
                last_action = "off: ok (graceful)"
                job = None
            else:
                j["stage"] = "settle"
                j["t0"] = time.ticks_ms()
            return
        if _elapsed_ms(j) > SHUTDOWN_TIMEOUT_S * 1000:
            if j["kind"] == "off":
                _escalate_off()
            else:
                _escalate_restart()
        return  # still up (or unknown): keep waiting

    if st == "settle":
        if _elapsed_ms(j) > SETTLE_S * 1000:
            j["stage"] = "tap_wake"
        return

    if st == "tap_wake":
        last_action = j["kind"] + ": powering on"
        button_tap()
        j["boots"] += 1
        j["stage"] = "boot_wait"
        j["t0"] = time.ticks_ms()
        return

    if st == "boot_wait":
        p = probe_ok()
        if p is True:
            last_action = (
                "restart: ok"
                if not j["escalated"]
                else "restart: ok (after escalation)"
            )
            job = None
            return
        if _elapsed_ms(j) > BOOT_TIMEOUT_S * 1000:
            if j["boots"] < MAX_BOOT_ATTEMPTS:
                _escalate_restart()
            else:
                last_action = "restart: FAILED (no sshd response)"
                job = None
        return

    if st == "off_confirm":
        p = probe_ok()
        if p is False:
            last_action = "off: ok (forced)"
            job = None
        elif _elapsed_ms(j) > 30_000:
            last_action = "off: FAILED (still responding)"
            job = None
        return


# --- LAN HTTP handling (pure logic; exercised by tests/test_offline.py) ------
def _parse_query(qs):
    query = {}
    for field in qs.split("&"):
        if "=" in field:
            key, _, val = field.partition("=")
            query[key] = val
    return query


def _status_body():
    p = probe_ok()
    if p is True:
        server = "up"
    elif p is False:
        server = "down"
    else:
        server = "unknown"
    return {
        "power": ("on" if power_on else "off") if RELAY_POWER_ENABLED else None,
        "server": server,
        "job": job_summary(),
        "last_action": last_action,
        "uptime_s": time.ticks_ms() // 1000,
        "fw": FW_VERSION,
        "cloud": {
            "enabled": CLOUD_ENABLED,
            "host": CLOUD_HOST,
            "fail_streak": _cloud_fail_streak,
            "pending_ack": pending_ack,
        },
    }


def handle_request(line):
    """
    Handle one HTTP request line, e.g. GET /cycle?tok=abc&secs=5 HTTP/1.1
    Returns (status_string, body_dict, deferred_action). deferred_action is
    ("cycle", secs) or None; the server sends the response FIRST, then runs
    it (the hard cut blocks for `secs`).
    """
    parts = line.split()
    if len(parts) < 2:
        return "400 Bad Request", {"error": "bad request"}, None
    method, target = parts[0], parts[1]
    if method != "GET":
        return "405 Method Not Allowed", {"error": "GET only"}, None

    path, _, query_str = target.partition("?")
    query = _parse_query(query_str)

    # `not TOKEN`: empty-config fail-closed guard ("" would match ?tok=).
    if not TOKEN or query.get("tok") != TOKEN:
        return "403 Forbidden", {"error": "bad token"}, None

    if path == "/status":
        return "200 OK", _status_body(), None

    # Commands are rejected while a graceful job is in flight
    if job is not None and path in ("/on", "/off", "/cycle", "/restart"):
        return "409 Conflict", {"error": "busy", "job": job_summary()}, None

    if path == "/on":
        cmd_on()
        return "200 OK", {"action": "on"}, None

    if not _cmd_allowed():
        return (
            "429 Too Many Requests",
            {
                "error": "rate limited",
                "retry_after_s": MIN_CMD_INTERVAL,
            },
            None,
        )

    if path == "/off":
        _mark_cmd()
        err, label = _do_off(query.get("hard") == "1")
        if err:
            return "400 Bad Request", {"error": err}, None
        return "200 OK", {"action": label}, None

    if path == "/cycle":
        if not RELAY_POWER_ENABLED:
            return "400 Bad Request", {"error": "no relay channel; use /restart"}, None
        secs = _clamp_secs(query.get("secs"))
        _mark_cmd()
        return (
            "200 OK",
            {
                "result": "cycling",
                "secs": secs,
                "note": "power returns automatically",
            },
            ("cycle", secs),
        )

    if path == "/restart":
        _mark_cmd()
        if not BUTTON_ENABLED:
            if not RELAY_POWER_ENABLED:
                return "400 Bad Request", {"error": "no channel configured"}, None
            secs = _clamp_secs(query.get("secs"))
            return (
                "200 OK",
                {
                    "result": "cycling",
                    "secs": secs,
                    "note": "relay-only build: restart is a hard cycle",
                },
                ("cycle", secs),
            )
        start_restart()
        return "200 OK", {"action": "restart started", "job": job_summary()}, None

    return "404 Not Found", {"error": "unknown path"}, None


# --- Cloud relay (Worker mailbox) ---------------------------------------------
def _tls_wrap(sock, host):
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            # No CA bundle on the Pico (RAM): we deliberately skip server
            # certificate validation. Threat model accepts the worst case
            # (a MITM can power-cycle the server). See DESIGN.md.
            ctx.verify_mode = ssl.CERT_NONE
        except Exception:
            pass
        return ctx.wrap_socket(sock, server_hostname=host)
    except Exception:
        pass
    return ssl.wrap_socket(sock, server_hostname=host)  # older builds


def _dechunk(headers, body):
    """Minimal chunked-transfer decoding (HTTP/1.0 requests shouldn't get
    chunked replies, but be robust anyway)."""
    if b"chunked" not in headers.lower():
        return body
    out = b""
    while body:
        line, _, rest = body.partition(b"\r\n")
        try:
            size = int(line.split(b";")[0], 16)
        except ValueError:
            return body  # not actually chunked: return raw
        if size == 0:
            break
        out += rest[:size]
        body = rest[size + 2 :]
    return out


def _cloud_post(path, obj):
    """POST obj as JSON to https://CLOUD_HOST/path. Returns the parsed JSON
    response as a dict. Raises on any failure. One connection per call."""
    body = json.dumps(obj)
    addr = socket.getaddrinfo(CLOUD_HOST, 443)[0][-1]
    s = socket.socket()
    s.settimeout(CLOUD_TIMEOUT_S)
    s.connect(addr)
    s = _tls_wrap(s, CLOUD_HOST)
    try:
        req = (
            "POST /%s HTTP/1.0\r\n"
            "Host: %s\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: %d\r\n"
            "Connection: close\r\n\r\n%s"
        ) % (path.lstrip("/"), CLOUD_HOST, len(body), body)
        s.sendall(req.encode())
        resp = b""
        while True:
            chunk = s.recv(256)
            if not chunk:
                break
            resp += chunk
            if len(resp) > 2048:
                break
    finally:
        try:
            s.close()
        except Exception:
            pass
    head, _, payload = resp.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n")[0].decode()
    if " 200" not in status_line:
        raise OSError("cloud status: " + status_line)
    payload = _dechunk(head, payload)
    return json.loads(payload.decode())


_cloud_due_ms = None
_cloud_fail_streak = 0


def _cloud_due():
    global _cloud_due_ms
    if _cloud_due_ms is None:
        return True
    return time.ticks_diff(time.ticks_ms(), _cloud_due_ms) >= 0


def _cloud_schedule_next():
    global _cloud_due_ms
    backoff = POLL_INTERVAL_S * 1000 * (min(_cloud_fail_streak, 5) + 1)
    _cloud_due_ms = time.ticks_add(time.ticks_ms(), backoff)


def _cloud_poll():
    """One poll round-trip: report state + ack, fetch and run any command."""
    global pending_ack
    payload = {
        "power": ("on" if power_on else "off") if RELAY_POWER_ENABLED else None,
        "uptime_s": time.ticks_ms() // 1000,
        "last_action": last_action,
        "fw": FW_VERSION,
        "job": job_summary(),
    }
    if pending_ack is not None:
        payload["ack"] = pending_ack
    resp = _cloud_post("poll?tok=" + TOKEN, payload)
    if pending_ack is not None and resp.get("acked") == pending_ack:
        pending_ack = None
    cmd = resp.get("cmd")
    if cmd:
        secs = handle_cloud_cmd(cmd)
        if secs:
            cycle_power(secs)  # blocking hard cycle


def handle_cloud_cmd(cmd):
    """Execute one command from the cloud mailbox. Returns secs-to-cycle for
    a hard cycle (caller blocks on it), else None. Sets pending_ack once a
    command is executed or deliberately dropped (busy/invalid)."""
    global pending_ack, last_action
    action = cmd.get("action")
    cid = cmd.get("id")

    if action == "on":
        if job is None:
            cmd_on()
        pending_ack = cid
        return None

    if action not in ("off", "cycle", "restart"):
        pending_ack = cid  # unknown action: drop it
        return None

    if job is not None:
        pending_ack = cid  # busy: drop, user can retry
        return None

    if not _cmd_allowed():
        return None  # rate limited: leave un-acked, retried next poll

    _mark_cmd()
    pending_ack = cid

    if action == "off":
        _do_off(False)
        return None
    if action == "cycle":
        err, secs = _do_cycle(cmd.get("secs"))
        if err:
            # Button-only build: record it instead of a silent no-op.
            last_action = "cycle: FAILED (needs the Build B relay channel)"
        return None if err else secs
    # restart
    err, secs = _do_restart(cmd.get("secs"))
    return None if err else secs


# --- WiFi -----------------------------------------------------------------------
wlan = network.WLAN(network.STA_IF)
wlan.active(True)
try:
    wlan.config(pm=0xA11140)  # keep the radio awake: always reachable
except Exception:
    pass

_wifi_try_ms = 0
_was_connected = False


def ensure_wifi():
    """Non-blocking: kick off a (re)connect attempt at most every 5 s."""
    global _wifi_try_ms
    if wlan.isconnected():
        return
    if time.ticks_diff(time.ticks_ms(), _wifi_try_ms) < 5000:
        return
    _wifi_try_ms = time.ticks_ms()
    try:
        wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    except Exception:
        pass


# --- Server ----------------------------------------------------------------------
def serve():
    global _was_connected, _cloud_fail_streak
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", HTTP_PORT))
    srv.listen(2)
    srv.settimeout(0.5)
    print(
        "PiReset serving on port %d (relay=%s button=%s cloud=%s)"
        % (HTTP_PORT, RELAY_POWER_ENABLED, BUTTON_ENABLED, CLOUD_ENABLED)
    )

    while True:
        wdt.feed()
        ensure_wifi()
        connected = wlan.isconnected()
        if connected and not _was_connected:
            print("WiFi connected, IP:", wlan.ifconfig()[0])
        _was_connected = connected
        led.value(1 if connected else 0)

        # advance any graceful job, one step per loop
        job_tick()

        # cloud poll when due (backoff grows while it keeps failing)
        if CLOUD_ENABLED and connected and _cloud_due():
            try:
                _cloud_poll()
                _cloud_fail_streak = 0
            except Exception as exc:
                _cloud_fail_streak += 1
                print("cloud poll failed (%d):" % _cloud_fail_streak, exc)
            _cloud_schedule_next()

        try:
            conn, addr = srv.accept()
        except OSError:
            continue  # accept timeout -> housekeeping loop

        status, body, deferred = "500 Internal Server Error", {"error": "server"}, None
        try:
            conn.settimeout(2)
            req = conn.recv(512)
            line = req.decode().split("\r\n")[0] if req else ""
            status, body, deferred = handle_request(line)
            if status.startswith("200") and len(line.split()) > 1:
                print("%s -> %s" % (line.split()[1], status))
        except Exception as exc:
            body = {"error": str(exc)}
        try:
            payload = json.dumps(body)
            header = (
                "HTTP/1.0 %s\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: %d\r\n"
                "Connection: close\r\n\r\n"
            ) % (status, len(payload))
            conn.sendall(header.encode() + payload.encode())
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

        if deferred and deferred[0] == "cycle":
            print("hard cycle: cutting power for %d s" % deferred[1])
            cycle_power(deferred[1])
            print("power restored")


def main():
    print("PiReset v%s - channels idle (server power ON, button released)" % FW_VERSION)
    serve()


if __name__ == "__main__":
    main()
