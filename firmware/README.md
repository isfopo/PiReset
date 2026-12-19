# PiReset firmware

MicroPython for the Raspberry Pi Pico W. Two files go on the board:
`main.py` (logic — don't edit) and `config.py` (yours to edit).

## Flashing

1. Put the Pico W into bootloader mode (hold BOOTSEL while plugging USB)
   and drag over the latest **Pico W** MicroPython UF2 from
   <https://micropython.org/download/?port=rp2&board=RPI_PICO_W>.
2. Edit `config.py` before copying:
   - `WIFI_SSID` / `WIFI_PASSWORD`
   - `PROBE_HOST` — your Pi 5's LAN IP (reserve it in DHCP; the probe
     verifies the server by reading its SSH banner on port 22)
   - `TOKEN` — rotate it if this repo ever leaves your machine:
     `openssl rand -hex 8` (must match the Worker's `TOKEN`, see below)
   - Build choice: leave `RELAY_POWER_ENABLED = True` for Build B (with
     the USB-C splice); set it `False` for Build A (button-only, Pico
     powered from the Pi's header 5V).
3. Copy with [mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html)
   from the repo root, per `requirements.txt`:

   ```
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   mpremote cp firmware/config.py :config.py
   mpremote cp firmware/main.py  :main.py
   mpremote reset
   ```

   (Or Thonny: select the Pico W interpreter, open both files, save to the
   board as `config.py` / `main.py`.)
4. Watch the boot log and grab the IP:

   ```
   mpremote          # opens the REPL; replug or press reset to see boot
   ```

   LED solid = WiFi connected. Blinking forever = `config.py` missing or
   broken. Fast blink = both hardware channels disabled in config.

The cloud relay stays **off** (LAN-only) until you deploy the Worker and
set `CLOUD_HOST` — the firmware prints a note and disables it
automatically when the placeholder is still there.

## LAN API (bench/testing)

All GET with `?tok=<TOKEN>`, port 80:

| GET                          | Effect                                              |
|------------------------------|-----------------------------------------------------|
| `/status?tok=T`              | power, server up/down/unknown, active job, last action, cloud state, fw |
| `/on?tok=T`                  | restore power + wake tap (never rate-limited)       |
| `/off?tok=T`                 | graceful shutdown via the button (starts a job)     |
| `/off?tok=T&hard=1`          | hard relay cut, holds off (needs Build B)           |
| `/cycle?tok=T&secs=5`        | hard cut 3–30 s then restore (needs Build B)        |
| `/restart?tok=T`             | graceful restart job; hard cycle on relay-only builds |

- `off`/`cycle`/`restart` are rate-limited to one per `MIN_CMD_INTERVAL`
  (default 20 s); `status` and `on` never are.
- While a graceful job runs, other commands answer **409 busy** — watch
  `/status`, the job's `kind/stage/elapsed_s` updates live.
- Non-integer or missing `secs` falls back to `CUT_SECS`, matching the
  Worker's clamping.

## Cloud relay setup (after bench tests pass)

The remote path is a Cloudflare Worker + Durable Object "mailbox" that
the Pico polls over HTTPS every ~10 s — no port forwarding, works behind
CGNAT, no router changes at all.

```
cd worker
npm install
npm test          # 6 tests against the real Workers runtime, no account needed
npm run typecheck
```

Deploy — two options:

- **Continuous (recommended): merge `dev` into `main` on GitHub.** The
  repo's workflow (`.github/workflows/deploy.yml`) runs the worker's tests
  and typechecks, then deploys. Day-to-day work happens on `dev`; getting
  code onto `main` (PR or merge) is what deploys it. One-time setup:
  1. Cloudflare dashboard → Account API tokens → Create token → the
     **Edit Cloudflare Workers** template, scoped to your account.
  2. GitHub repo → Settings → Secrets and variables → Actions, add
     `CLOUDFLARE_API_TOKEN` (the token) and `CLOUDFLARE_ACCOUNT_ID`.
  3. Merge `dev` into `main` (or push `main` directly) with any change
     under `worker/`. The first run prints the URL; firmware-only pushes
     don't trigger a deploy.

- **Manual:** `npx wrangler login && npm run deploy` from `worker/`
  (fine for the first deploy or from a laptop).

Then:

1. Copy the printed URL (`https://pireset.<sub>.workers.dev`) into
   `config.py` as `CLOUD_HOST` and re-copy config to the board.
2. Bookmark the control page on your phone:
   `https://pireset.<sub>.workers.dev/ui?tok=<TOKEN>`
3. Test from cellular: the page shows `device: Ns ago`, power state and
   the event log; `Restart (graceful)` / `Hard cycle` / `Shut down` /
   `Power on` queue commands the Pico picks up within ~10 s.
4. Plain curl works too:

   ```
   curl -X POST "https://pireset.<sub>.workers.dev/cmd?tok=<TOKEN>&action=restart"
   ```

The token must be identical in `firmware/config.py` and
`worker/wrangler.jsonc` (`TOKEN`). To move the Worker side out of the
repo: delete the `vars` block from `wrangler.jsonc` and run
`wrangler secret put TOKEN`.

## Bring-up order (important)

Do **not** attach the Pi 5 until the bench steps pass. Full details and
multimeter checks in `../DESIGN.md`:

0. Relay module alone: continuity/polarity, idle = ch1 NC closed, ch2 NO
   open.
1. Bench: dummy load through the splice; exercise every LAN endpoint.
2. Fail-safe: pull the Pico's power tap mid-cut — load must come back ON.
3. J2 with the Pi on the bench before it goes in service.
4. Then in-service attach, voltage check, and finally the cloud tests.

## Config flags worth knowing (config.py)

- `RELAY_POWER_ENABLED` / `BUTTON_ENABLED` — the two hardware channels
  (Build B = both True; Build A = relay False).
- `RELAY_ACTIVE_LOW` / `BUTTON_ACTIVE_LOW` — trigger polarity of the
  relay module; if `/off?hard=1` behaves backwards, these are inverted.
- `RELAY_PIN` / `BUTTON_PIN` — GP18/GP19 defaults (physical pins 24/25).
- `SHUTDOWN_TIMEOUT_S`, `BOOT_TIMEOUT_S`, `MAX_BOOT_ATTEMPTS`,
  `BUTTON_TAP_MS`, `BUTTON_HOLD_MS` — graceful job tuning.
- `POLL_INTERVAL_S` — cloud poll cadence; latency is ~this plus one
  round trip.
- `WDT_TIMEOUT_MS` — hardware watchdog; any reset leaves the server ON.

## Offline tests

No hardware needed, from the repo root:

```
python3 tests/test_offline.py
```

Covers fail-safe init, both builds, the full graceful state machine
including every escalation path, the SSH-banner probe, rate limiting, and
the cloud poll/ack/backoff logic.
