#!/usr/bin/env python3
"""Offline tests for PiReset firmware. No hardware needed.

Stubs the MicroPython-only modules (machine, network, socket, ssl, time),
imports the real firmware/main.py, and exercises the HTTP routing, relay /
button channels, the graceful-restart state machine, the liveness probe and
the cloud-poll logic. Run from the repo root:

    python3 tests/test_offline.py
"""

import sys
import types
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parent.parent / "firmware"
sys.path.insert(0, str(FIRMWARE))


# ---- controllable clock ------------------------------------------------------
class FakeTime:
    def __init__(self):
        self.now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, a, b):
        return a - b

    def ticks_add(self, a, b):
        return a + b

    def sleep_ms(self, ms):
        self.now += ms  # time passes instantly in tests

    def time(self):
        return 12345.0


T = FakeTime()
pytime = types.ModuleType("time")
pytime.ticks_ms = T.ticks_ms
pytime.ticks_diff = T.ticks_diff
pytime.ticks_add = T.ticks_add
pytime.sleep_ms = T.sleep_ms
pytime.time = T.time


# ---- machine -----------------------------------------------------------------
class FakePin:
    OUT = 1
    IN = 0

    def __init__(self, id, mode=-1, value=None, pull=-1):
        self.id = id
        self.history = []
        self.value_ = 0 if value is None else value
        self.history.append(self.value_)

    def value(self, v=None):
        if v is None:
            return self.value_
        self.value_ = v
        self.history.append(v)

    def on(self):
        self.value(1)

    def off(self):
        self.value(0)


class FakeWDT:
    def __init__(self, timeout=0):
        self.timeout = timeout
        self.fed = 0

    def feed(self):
        self.fed += 1


machine = types.ModuleType("machine")
machine.Pin = FakePin
machine.WDT = FakeWDT


# ---- network -----------------------------------------------------------------
class FakeWLAN:
    def __init__(self, *a, **k):
        self._c = False

    def active(self, v):
        pass

    def config(self, *a, **k):
        if a and a[0] == "mac":
            return bytes.fromhex("28cdc1000000")
        return None

    def isconnected(self):
        return self._c

    def connect(self, *a, **k):
        self._c = True

    def ifconfig(self):
        return ("10.0.0.50",)

    def status(self, *a, **k):
        return -60


network = types.ModuleType("network")
network.STA_IF = 0
network.WLAN = FakeWLAN

# ---- socket (scriptable for the probe) ----------------------------------------
SOCK_STATE = {
    "dns_raise": False,
    "connect_raise": False,
    "recv_raise": False,
    "banner": b"SSH-2.0-OpenSSH_9.6\r\n",
    "http_response": None,
}

CONNS = []  # every FakeConn created, so tests can inspect what was sent


class FakeConn:
    def __init__(self):
        self.sent = b""
        self.closed = False

    def settimeout(self, t):
        pass

    def connect(self, addr):
        if SOCK_STATE["connect_raise"]:
            raise OSError("refused")

    def sendall(self, data):
        self.sent += data

    def recv(self, n):
        if SOCK_STATE["recv_raise"]:
            raise OSError("timeout")
        if SOCK_STATE["http_response"] is not None:
            r = SOCK_STATE["http_response"]
            SOCK_STATE["http_response"] = None
            return r
        b = SOCK_STATE["banner"]
        SOCK_STATE["banner"] = b""
        return b

    def close(self):
        self.closed = True


socket = types.ModuleType("socket")
socket.AF_INET = 2
socket.SOCK_STREAM = 1
socket.SOL_SOCKET = 1
socket.SO_REUSEADDR = 2


def _getaddrinfo(host, port):
    if SOCK_STATE["dns_raise"]:
        raise OSError("dns failure")
    return [(2, 1, 0, "", ("1.2.3.4", port))]


socket.getaddrinfo = _getaddrinfo


def _new_conn():
    c = FakeConn()
    CONNS.append(c)
    return c


socket.socket = _new_conn


# ---- ssl -----------------------------------------------------------------------
class FakeSSLContext:
    def __init__(self, proto):
        self.verify_mode = None

    def wrap_socket(self, sock, server_hostname=None):
        return sock


ssl = types.ModuleType("ssl")
ssl.PROTOCOL_TLS_CLIENT = 0
ssl.CERT_NONE = 0
ssl.SSLContext = FakeSSLContext
ssl.wrap_socket = lambda sock, server_hostname=None: sock

sys.modules["machine"] = machine
sys.modules["network"] = network
sys.modules["socket"] = socket
sys.modules["ssl"] = ssl
sys.modules["time"] = pytime

import config  # noqa: E402
import main  # noqa: E402

ORIG_DO_PROBE = main._do_probe
# config.py ships TOKEN = "" (the repo is public - the real token is a
# local secret), so inject one into the module-under-test for the bulk of
# the suite; the empty-token fail-closed guard is checked explicitly below.
TOK = "offline-test-token-0123456789"
main.TOKEN = TOK


def req(path):
    return main.handle_request("GET %s HTTP/1.1" % path)


def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    assert cond, name


def reset_state():
    """Clean slate between test groups."""
    main.job = None
    main.pending_ack = None
    main.last_cmd_ms = None
    main._probe_result = None
    SOCK_STATE["dns_raise"] = False
    SOCK_STATE["connect_raise"] = False
    SOCK_STATE["recv_raise"] = False
    SOCK_STATE["banner"] = b"SSH-2.0-OpenSSH_9.6\r\n"
    SOCK_STATE["http_response"] = None


def set_probe(v):
    """Make probe_ok() return v (True/False/None) with a cold cache."""
    main._probe_result = None
    main._do_probe = lambda: v


def run_ticks(n):
    for _ in range(n):
        main.job_tick()


# =============================================================================
# 1. fail-safe init: both channels idle at boot (server ON, button released)
# =============================================================================
if config.RELAY_POWER_ENABLED:
    check(
        "relay initialized de-energized (server ON at boot)",
        main.relay.value() == 1 and main.relay.history == [1] and main.power_on is True,
    )
else:
    check("Build A: no relay pin constructed at boot", main.relay is None)
check("button initialized released", main.btn.value() == 1 and main.btn.history == [1])
check("no job at boot", main.job is None)

# The shipped default is Build A (button-only), but the suite must keep
# covering the relay (Build B) paths too: install a relay pin exactly as
# main's own boot code would have, and enable the flag from here on.
if main.relay is None:
    main.relay = machine.Pin(config.RELAY_PIN, machine.Pin.OUT, value=main._COIL_OFF)
    main.RELAY_POWER_ENABLED = True

# 2. status
st, body, act = req("/status?tok=%s" % TOK)
check(
    "status 200 with expected fields",
    st == "200 OK"
    and body["power"] == "on"
    and act is None
    and body["server"] in ("up", "down", "unknown")
    and "job" in body
    and "last_action" in body
    and "cloud" in body
    and body["fw"] == main.FW_VERSION,
)

# 3. auth / routing
check("bad token -> 403", req("/status?tok=wrong")[0] == "403 Forbidden")
# empty-token fail-closed guard: an unconfigured board refuses everything,
# including a request whose tok= matches the empty default.
_saved_tok = main.TOKEN
main.TOKEN = ""
check(
    "empty token -> 403 even with matching empty tok=",
    req("/status?tok=")[0] == "403 Forbidden",
)
check(
    "empty token -> 403 without tok",
    req("/status")[0] == "403 Forbidden",
)
main.TOKEN = _saved_tok
check("unknown path -> 404", req("/nope?tok=%s" % TOK)[0] == "404 Not Found")
check(
    "POST -> 405",
    main.handle_request("POST /cycle?tok=%s HTTP/1.1" % TOK)[0]
    == "405 Method Not Allowed",
)
check("garbage -> 400", main.handle_request("")[0] == "400 Bad Request")
check("truncated -> 400", main.handle_request("GET")[0] == "400 Bad Request")

# 4. hard off / on drive ch1 correctly (active-low module)
reset_state()
st, body, act = req("/off?tok=%s&hard=1" % TOK)
check(
    "off?hard=1 energizes ch1 (cut), power off",
    st == "200 OK" and main.relay.value() == 0 and main.power_on is False,
)
st, body, act = req("/on?tok=%s" % TOK)
check(
    "on de-energizes ch1 and blips ch2 (wake tap)",
    st == "200 OK"
    and main.relay.value() == 1
    and main.power_on is True
    and main.btn.history[-2:] == [0, 1],
)

# 5. cycle clamps, defers, and needs the relay channel
# (clear last_cmd_ms between requests so the rate limiter stays out of the
#  way; its behaviour is group 6's job)
reset_state()
st, body, act = req("/cycle?tok=%s&secs=99" % TOK)
check(
    "cycle clamps secs to 30 and defers",
    st == "200 OK" and body["secs"] == 30 and act == ("cycle", 30),
)
main.last_cmd_ms = None
st, body, act = req("/cycle?tok=%s&secs=1" % TOK)
check("cycle clamps secs to 3", st == "200 OK" and body["secs"] == 3)
main.last_cmd_ms = None
st, body, act = req("/cycle?tok=%s&secs=abc" % TOK)
check(
    "non-integer secs falls back to CUT_SECS (matches the Worker)",
    st == "200 OK" and body["secs"] == config.CUT_SECS,
)
main.last_cmd_ms = None
st, body, act = req("/cycle?tok=%s" % TOK)
check("missing secs also defaults to CUT_SECS", body["secs"] == config.CUT_SECS)

saved_flags = (main.RELAY_POWER_ENABLED, main.BUTTON_ENABLED)
main.RELAY_POWER_ENABLED = False  # simulate Build A (button-only)
reset_state()
st, body, act = req("/cycle?tok=%s" % TOK)
check("cycle without relay channel -> 400", st == "400 Bad Request")
st, body, act = req("/off?tok=%s&hard=1" % TOK)
check("hard off without relay channel -> 400", st == "400 Bad Request")
main.RELAY_POWER_ENABLED, main.BUTTON_ENABLED = saved_flags

# 6. rate limiting: destructive commands limited, on/status exempt
reset_state()
st, body, act = req("/cycle?tok=%s" % TOK)
check("first destructive command allowed", st == "200 OK")
st, body, act = req("/cycle?tok=%s" % TOK)
check("immediate second cycle -> 429", st == "429 Too Many Requests")
st, body, act = req("/off?tok=%s&hard=1" % TOK)
check("immediate off also -> 429", st == "429 Too Many Requests")
st, body, act = req("/status?tok=%s" % TOK)
check("status never rate-limited", st == "200 OK")
st, body, act = req("/on?tok=%s" % TOK)
check("on never rate-limited", st == "200 OK")
main.last_cmd_ms -= config.MIN_CMD_INTERVAL * 1000
st, body, act = req("/cycle?tok=%s" % TOK)
check("destructive allowed again after interval", st == "200 OK")

# 7. graceful off: starts a job instead of cutting immediately
reset_state()
set_probe(True)
st, body, act = req("/off?tok=%s" % TOK)
check(
    "off (graceful) starts job, ch1 untouched",
    st == "200 OK"
    and main.job is not None
    and main.job["kind"] == "off"
    and main.relay.value() == 1
    and main.power_on is True,
)
main.job_tick()  # probe_start -> tap_shutdown
main.job_tick()  # tap fired -> shutdown_wait
check("graceful off reached shutdown_wait", main.job["stage"] == "shutdown_wait")
set_probe(False)
main.job_tick()  # sshd gone -> done
check(
    "graceful off completes cleanly",
    main.job is None and main.last_action == "off: ok (graceful)",
)

# 8. busy: commands rejected while a job runs, status stays live
reset_state()
set_probe(True)
main.start_restart()
st, body, act = req("/restart?tok=%s" % TOK)
check("restart while busy -> 409", st == "409 Conflict")
st, body, act = req("/cycle?tok=%s" % TOK)
check("cycle while busy -> 409", st == "409 Conflict")
st, body, act = req("/status?tok=%s" % TOK)
check(
    "status while busy -> 200 with job summary",
    st == "200 OK" and body["job"] is not None and body["job"]["kind"] == "restart",
)
main.job = None

# 9. restart endpoint variants
reset_state()
set_probe(True)
st, body, act = req("/restart?tok=%s" % TOK)
check(
    "restart (Build B) starts graceful job",
    st == "200 OK" and main.job is not None and act is None,
)
main.job = None
main.RELAY_POWER_ENABLED = False  # relay-only build is impossible here
main.BUTTON_ENABLED = False  # ...but check the no-channel error
main.last_cmd_ms = None  # the /restart above marked; keep this check clean
st, body, act = req("/restart?tok=%s" % TOK)
check("restart with no channel -> 400", st == "400 Bad Request")
main.RELAY_POWER_ENABLED, main.BUTTON_ENABLED = saved_flags

# 10. graceful restart: full happy walk
reset_state()
set_probe(True)
main.start_restart()
main.job_tick()
check("probe_start (up) -> tap_shutdown", main.job["stage"] == "tap_shutdown")
main.job_tick()
check("tap fired -> shutdown_wait", main.job["stage"] == "shutdown_wait")
set_probe(True)
main.job_tick()
check("still up: stays in shutdown_wait", main.job["stage"] == "shutdown_wait")
set_probe(False)
main.job_tick()
check("sshd down -> settle", main.job["stage"] == "settle")
T.now += config.SETTLE_S * 1000 + 100
main.job_tick()
check("settle elapsed -> tap_wake", main.job["stage"] == "tap_wake")
main.job_tick()
check(
    "wake tap fired -> boot_wait, boots=1",
    main.job["stage"] == "boot_wait" and main.job["boots"] == 1,
)
set_probe(True)
main.job_tick()
check(
    "sshd back -> restart: ok", main.job is None and main.last_action == "restart: ok"
)

# 11. frozen OS: shutdown never happens, escalates to relay hard cycle
reset_state()
set_probe(True)
main.start_restart()
run_ticks(2)  # probe_start -> tap -> shutdown_wait
check("frozen: waiting in shutdown_wait", main.job["stage"] == "shutdown_wait")
set_probe(True)
T.now += config.SHUTDOWN_TIMEOUT_S * 1000 + 100
main.job_tick()  # timeout -> escalate via ch1
check(
    "frozen: escalated, relay cycled, boot_wait",
    main.job["stage"] == "boot_wait"
    and main.job["boots"] == 1
    and main.job["escalated"] is True
    and main.relay.value() == 1,
)
set_probe(True)
main.job_tick()
check(
    "frozen: recovered after escalation",
    main.job is None and "after escalation" in main.last_action,
)

# 12. server down at start + boot failure path
reset_state()
set_probe(False)
main.start_restart()
main.job_tick()  # down -> escalate (relay cycle), boots=1
check("down at start: escalated to boot_wait", main.job["stage"] == "boot_wait")
set_probe(False)
T.now += config.BOOT_TIMEOUT_S * 1000 + 100
main.job_tick()  # boots(1) < 2 -> escalate again
check("second boot attempt", main.job["boots"] == 2)
T.now += config.BOOT_TIMEOUT_S * 1000 + 100
main.job_tick()  # boots >= 2 -> give up
check(
    "restart FAILED after max attempts",
    main.job is None and "FAILED" in main.last_action,
)

# 13. Build A (button-only): escalation uses the 10 s hold, not a relay
reset_state()
main.RELAY_POWER_ENABLED = False
set_probe(False)
main.start_restart()
main.job_tick()  # down -> escalate -> hold -> tap_wake
check(
    "Build A: escalate via button hold -> tap_wake",
    main.job["stage"] == "tap_wake" and main.btn.history[-2:] == [0, 1],
)
main.job_tick()  # wake tap -> boot_wait
set_probe(True)
main.job_tick()
check("Build A: restart completes", main.job is None and "ok" in main.last_action)

# Build A off: graceful tap ignored (frozen), force-off via hold
reset_state()
set_probe(True)
main.start_off()
run_ticks(2)  # tap -> shutdown_wait
set_probe(True)
T.now += config.SHUTDOWN_TIMEOUT_S * 1000 + 100
main.job_tick()  # timeout -> escalate_off -> hold -> off_confirm
check("Build A: off escalated to off_confirm", main.job["stage"] == "off_confirm")
set_probe(False)
main.job_tick()
check(
    "Build A: forced off completes",
    main.job is None and main.last_action == "off: ok (forced)",
)
main.RELAY_POWER_ENABLED, main.BUTTON_ENABLED = saved_flags

# 14. liveness probe: banner / refused / DNS-unknown
reset_state()
check("probe: banner read -> True", ORIG_DO_PROBE() is True)
SOCK_STATE["banner"] = b""  # connection closes with no data
main._probe_result = None
check("probe: empty banner -> False", ORIG_DO_PROBE() is False)
reset_state()
SOCK_STATE["connect_raise"] = True
check("probe: connection refused -> False", ORIG_DO_PROBE() is False)
reset_state()
SOCK_STATE["dns_raise"] = True
check("probe: DNS failure -> None (unknown, not down)", ORIG_DO_PROBE() is None)

# 15. cloud relay: delivery, ack round-trip, inline cycle, busy drop
reset_state()
main._do_probe = ORIG_DO_PROBE
ORIG_CLOUD_POST = main._cloud_post
calls = []


def fake_post(path, obj):
    calls.append((path, obj))
    return fake_post.resp


main._cloud_post = fake_post

# restart delivered -> job started, ack pending
fake_post.resp = {"cmd": {"id": "c1", "action": "restart"}, "acked": None}
main._cloud_poll()
check(
    "cloud: restart delivered and started",
    main.job is not None and main.job["kind"] == "restart" and main.pending_ack == "c1",
)
check(
    "cloud: poll payload carries state",
    calls[-1][1]["fw"] == main.FW_VERSION and "job" in calls[-1][1],
)

# ack round-trip clears pending
main.job = None
fake_post.resp = {"cmd": None, "acked": "c1"}
main._cloud_poll()
check("cloud: ack round-trip clears pending_ack", main.pending_ack is None)

# cycle command executes inline (power restored afterwards)
reset_state()
main._cloud_post = fake_post
fake_post.resp = {"cmd": {"id": "c2", "action": "cycle", "secs": 7}, "acked": None}
main._cloud_poll()
check(
    "cloud: cycle executed inline",
    main.power_on is True
    and main.last_action == "cycle 7s"
    and main.pending_ack == "c2"
    and main.relay.history[-2:] == [0, 1],
)

# on command
main.last_cmd_ms = None
fake_post.resp = {"cmd": {"id": "c3", "action": "on"}, "acked": None}
main._cloud_poll()
check("cloud: on executed", main.last_action == "on" and main.pending_ack == "c3")

# busy: destructive cloud command is acked and dropped
main.pending_ack = None
main.start_restart()
main.last_cmd_ms = None
fake_post.resp = {"cmd": {"id": "c4", "action": "off"}, "acked": None}
main._cloud_poll()
check(
    "cloud: off while busy dropped (job untouched, acked)",
    main.job["kind"] == "restart" and main.pending_ack == "c4",
)
main.job = None

# unknown action: acked and dropped
main.pending_ack = None
main.last_cmd_ms = None
fake_post.resp = {"cmd": {"id": "c5", "action": "reboot"}, "acked": None}
main._cloud_poll()
check("cloud: unknown action dropped and acked", main.pending_ack == "c5")

# rate-limited: NOT acked, so the Worker re-delivers next poll
main.pending_ack = None
main._mark_cmd()
fake_post.resp = {"cmd": {"id": "c6", "action": "cycle", "secs": 5}, "acked": None}
main._cloud_poll()
check(
    "cloud: rate-limited command not acked (will retry)",
    main.pending_ack is None and main.power_on is True,
)

# 15b. _cloud_post over the stub stack: request format + response parsing
reset_state()
main._cloud_post = ORIG_CLOUD_POST
main.CLOUD_HOST = "pireset.example.workers.dev"
SOCK_STATE["http_response"] = (
    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
    b'{"cmd": null, "acked": "c1"}'
)
SOCK_STATE["banner"] = b""  # keep the SSH banner out of this response
obj = main._cloud_post("poll?tok=" + TOK, {"a": 1})
check(
    "_cloud_post parses a 200 JSON response",
    obj == {"cmd": None, "acked": "c1"},
)
sent = CONNS[-1].sent
check(
    "_cloud_post sends a proper HTTP/1.0 POST",
    sent.startswith(("POST /poll?tok=%s HTTP/1.0\r\n" % TOK).encode())
    and b"Host: pireset.example.workers.dev\r\n" in sent
    and b"Content-Type: application/json\r\n" in sent
    and sent.endswith(b'{"a": 1}'),
)
SOCK_STATE["http_response"] = b"HTTP/1.1 503 Service Unavailable\r\n\r\n"
try:
    main._cloud_post("status?tok=" + TOK, {})
    check("_cloud_post raises on non-200", False)
except OSError:
    check("_cloud_post raises on non-200", True)
main.CLOUD_HOST = config.CLOUD_HOST

# 15c. cloud poll backoff grows with the failure streak, capped at 6x
main._cloud_fail_streak = 2
main._cloud_due_ms = None
main._cloud_schedule_next()
check(
    "cloud backoff = interval * (streak+1)",
    T.ticks_diff(main._cloud_due_ms, T.now) == config.POLL_INTERVAL_S * 1000 * 3,
)
main._cloud_fail_streak = 9
main._cloud_schedule_next()
check(
    "cloud backoff capped at 6x interval",
    T.ticks_diff(main._cloud_due_ms, T.now) == config.POLL_INTERVAL_S * 1000 * 6,
)
main._cloud_fail_streak = 0
main._cloud_due_ms = None

# 15b. button-only build: cloud cycle is acked and recorded as failed
reset_state()
saved_flags = (main.RELAY_POWER_ENABLED, main.BUTTON_ENABLED)
main.RELAY_POWER_ENABLED = False
_cloud_r = main.handle_cloud_cmd({"id": "cx", "action": "cycle", "secs": 5})
check(
    "Build A cloud cycle acked and recorded as FAILED",
    _cloud_r is None and main.pending_ack == "cx" and "FAILED" in main.last_action,
)
main.RELAY_POWER_ENABLED, main.BUTTON_ENABLED = saved_flags
reset_state()

# 16. chunked-response fallback decoder
hdr = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked"
check(
    "_dechunk decodes chunked body",
    main._dechunk(hdr, b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n") == b"hello world",
)
check(
    "_dechunk passes through non-chunked body",
    main._dechunk(b"HTTP/1.1 200 OK", b'{"a":1}') == b'{"a":1}',
)

# 17. config sanity + cloud placeholder guard
check(
    "shipped config TOKEN is empty (real token is a local secret)",
    config.TOKEN == "",
)
check(
    "at least one hardware channel enabled",
    config.RELAY_POWER_ENABLED or config.BUTTON_ENABLED,
)
check(
    "shipped default is Build A (button-only; hard cut is the Build B upgrade)",
    config.RELAY_POWER_ENABLED is False and config.BUTTON_ENABLED is True,
)
check("cut duration within clamp range", 3 <= config.CUT_SECS <= 30)
check("probe host configured", bool(config.PROBE_HOST))
check("placeholder CLOUD_HOST disables cloud at boot", main.CLOUD_ENABLED is False)
main.CLOUD_HOST = "pireset.example.workers.dev"
main.CLOUD_ENABLED = True
st, body, act = req("/status?tok=%s" % TOK)
check(
    "real CLOUD_HOST shows enabled in status",
    body["cloud"]["enabled"] is True
    and body["cloud"]["host"] == "pireset.example.workers.dev",
)
main.CLOUD_HOST = config.CLOUD_HOST
main.CLOUD_ENABLED = False

print("\nAll offline tests passed.")
