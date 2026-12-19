# PiReset configuration - EDIT BEFORE FLASHING, then copy to the board.

# --- WiFi ---
WIFI_SSID = "YOUR_WIFI_NAME"
WIFI_PASSWORD = "YOUR_WIFI_PASSWORD"

# --- Security ---
# Shared secret used by BOTH the LAN endpoints and the Worker URL.
#   http://<pico-ip>/cycle?tok=<TOKEN>
#   https://pireset.<sub>.workers.dev/ui?tok=<TOKEN>
# THE REPO IS PUBLIC, SO THE TOKEN NEVER LIVES HERE. This ships empty and
# the firmware fails closed (every request 403, cloud relay off) until
# you set it in YOUR LOCAL COPY before flashing - never commit the value.
# Generate one:  openssl rand -hex 8
# The SAME value goes in three places, none committed:
#   1. here, in the local config.py you actually flash
#   2. worker/.dev.vars  ->  TOKEN=<value>  (local worker tests)
#   3. GitHub repo secret TOKEN (CI deploys it as the Worker's secret)
TOKEN = ""

# --- Hardware channels (pick your build) ---
# Build B (full): relay ch1 cuts the 5V line (USB-C splice) AND relay ch2
#                 bridges the Pi 5 J2 power-button pads. Both True.
# Build A (button-only): no USB-C splice at all; Pico taps 5V from the Pi's
#                 GPIO header instead. RELAY_POWER_ENABLED=False.
RELAY_POWER_ENABLED = True  # ch1: 5V cut through NC contact (needs splice)
BUTTON_ENABLED = True  # ch2: J2 power-button bridge through NO contact
RELAY_PIN = 18  # GP18 = physical pin 24 (GND next door, pin 23)
BUTTON_PIN = 19  # GP19 = physical pin 25
RELAY_ACTIVE_LOW = True  # low-level-trigger modules (IN low = coil ON)
BUTTON_ACTIVE_LOW = True  # same module -> same polarity

# --- Server liveness probe ---
# The Pico verifies the server by reading the SSH banner: must point at the
# Pi 5 (DHCP-reserved LAN IP) and sshd must be running there.
PROBE_HOST = "10.0.0.5"  # <-- your Pi 5's LAN IP
PROBE_PORT = 22
PROBE_TIMEOUT_S = 2

# --- Graceful restart tuning ---
BUTTON_TAP_MS = 150  # button "press" duration
BUTTON_HOLD_MS = 10000  # force-off press (PMIC level; works when frozen)
SHUTDOWN_TIMEOUT_S = 90  # grace before escalating a stalled shutdown
SETTLE_S = 3  # pause between "shutdown confirmed" and wake
BOOT_TIMEOUT_S = 180  # grace for the server to boot and answer SSH
MAX_BOOT_ATTEMPTS = 2  # graceful try + one hard escalation

# --- Behaviour ---
CUT_SECS = 5  # hard-cycle cut duration (clamped 3-30)
MIN_CMD_INTERVAL = 20  # min seconds between destructive commands

# --- Cloud relay (Cloudflare Worker) ---
CLOUD_ENABLED = True
CLOUD_HOST = "pireset.YOURSUBDOMAIN.workers.dev"  # <-- set after deploying worker/
POLL_INTERVAL_S = 10  # trigger latency is ~this plus a round trip
CLOUD_TIMEOUT_S = 10

# --- HTTP (LAN, also your bench-test interface) ---
HTTP_PORT = 80

# --- Watchdog ---
WDT_TIMEOUT_MS = 30000  # Pico self-watchdog; any reset leaves server ON
