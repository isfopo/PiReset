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
   - `TOKEN` — **required before flashing**: the file ships empty and the
     firmware fails closed (every request 403, cloud disabled) until you
     set one. The repo is public, so the real value is never committed —
     it lives only in your local copy. `openssl rand -hex 8`; the same
     value goes in `worker/.dev.vars` and the GitHub secret `TOKEN`
     (see "Cloud relay setup").
   - Build: the shipped default is button-only (`RELAY_POWER_ENABLED =
     False`, Pico powered from the Pi's header 5V). Flip it to `True`
     only when you do the Build B hard-cut upgrade (DESIGN.md →
     "Next steps: Build B").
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

   LED solid = WiFi connected. Fast blink forever = `config.py` missing
   or broken. Slow blink = both hardware channels disabled in config.

The cloud relay stays **off** (LAN-only) until you deploy the Worker and
set `CLOUD_HOST` — the firmware prints a note and disables it
automatically when the placeholder is still there.

## LAN API (bench/testing)

All GET with `?tok=<TOKEN>`, port 80:

| GET                          | Effect                                              |
|------------------------------|-----------------------------------------------------|
| `/status?tok=T`              | power, server up/down/unknown, active job, last action, cloud state, fw |
| `/on?tok=T`                  | wake tap — harmless if already up (never rate-limited) |
| `/off?tok=T`                 | graceful shutdown via the button (starts a job)     |
| `/off?tok=T&hard=1`          | hard relay cut, holds off — 400 until the Build B upgrade |
| `/cycle?tok=T&secs=5`        | hard cut 3–30 s then restore — 400 until the Build B upgrade |
| `/restart?tok=T`             | graceful restart job (probe → shutdown → wake); PMIC force-off on stall |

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
# local tests read TOKEN from this gitignored file; use the SAME value
# as TOKEN in firmware/config.py
echo "TOKEN=$(openssl rand -hex 8)" > .dev.vars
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
     `CLOUDFLARE_API_TOKEN` (that API token), `CLOUDFLARE_ACCOUNT_ID`,
     and `TOKEN` (your control secret — same value as `TOKEN` in your
     local `config.py`). CI writes it to a throwaway `.dev.vars` for the
     test run and uploads it to the Worker as a Cloudflare secret; the
     token never appears in the repo.
  3. Merge `dev` into `main` (or push `main` directly) with any change
     under `worker/`. The first run prints the URL; firmware-only pushes
     don't trigger a deploy.

- **Manual:** `npx wrangler login && npm run deploy` from `worker/`, then
  set the secret once: `npx wrangler secret put TOKEN` (same value as
  `config.py`; prompts for the value). `wrangler dev` doesn't need this —
  it reads `.dev.vars`.

Then:

1. Copy the printed URL (`https://pireset.<sub>.workers.dev`) into
   `config.py` as `CLOUD_HOST` and re-copy config to the board.
2. Bookmark the control page on your phone:
   `https://pireset.<sub>.workers.dev/ui?tok=<TOKEN>`
3. Test from cellular: the page shows `device: Ns ago`, power state and
   the event log; `Restart (graceful)` / `Shut down` / `Power on` queue
   commands the Pico picks up within ~10 s. (The UI's `Hard cycle`
   button is commented out in
   `worker/src/frontend/index.html` until Build B; the `/cmd` API still
   accepts `action=cycle`, which the Pico acks and records as failed on
   this build.)
4. Plain curl works too:

   ```
   curl -X POST "https://pireset.<sub>.workers.dev/cmd?tok=<TOKEN>&action=restart"
   ```

The token never lives in this repo (it's public). One value, three
places, none committed: `TOKEN` in your local `firmware/config.py`,
`TOKEN=` in the gitignored `worker/.dev.vars` (local tests), and the
GitHub secret `TOKEN` (CI uploads it to the Worker).

## Bring-up order (important)

Do **not** attach the Pi 5 until the bench steps pass. Full details and
multimeter checks in `../DESIGN.md`:

0. Relay module alone: continuity/polarity — idle = ch2 NO open (ch1 NC
   closed on the module itself).
1. Bench: Pico on USB power, exercise the LAN endpoints (`/cycle` and
   `/off?hard=1` should answer 400).
2. Fail-safe: kill the Pico's power mid-job — the relay must release,
   server unaffected.
3. J2 with the Pi on the bench before it goes in service.
4. Then in-service attach and finally the cloud tests.

## Config flags worth knowing (config.py)

- `RELAY_POWER_ENABLED` / `BUTTON_ENABLED` — the two hardware channels.
  Shipped default: button only (`RELAY_POWER_ENABLED = False`); flip it
  for the Build B hard-cut upgrade.
- `RELAY_ACTIVE_LOW` / `BUTTON_ACTIVE_LOW` — trigger polarity of the
  relay module; if the button channel behaves backwards, these are
  inverted.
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
