# PiReset — Remote Power Controller for Raspberry Pi 5

A Raspberry Pi Pico W that can reboot a headless Pi 5 server from anywhere
on the internet. It controls two things the Pi 5 already exposes in
hardware: its 5 V USB-C power line and its external power-button pads.
The Pi runs **no extra software** and has **no data link** to this device.

## Locked decisions

| Decision        | Choice                                                      |
|-----------------|-------------------------------------------------------------|
| Controller      | Raspberry Pi Pico W (on hand), MicroPython                  |
| ch1 — hard cut  | Relay interrupts the 5 V VBUS of a USB-C pass-through (Build B) |
| ch2 — graceful  | Relay bridges the Pi 5's **J2 external power-button pads** (both builds) |
| Pi-side changes | None — no software, no data lines, no GPIO handshake         |
| Remote trigger   | Cloudflare Worker "mailbox" (`worker/`), Pico polls over HTTPS every ~10 s |
| Local trigger   | Plain HTTP on the LAN (port 80) — kept for bench use        |

## Two hardware builds

|                          | Build A (button-only)          | Build B (full)                     |
|--------------------------|--------------------------------|------------------------------------|
| Graceful off/restart (ch2) | ✓                              | ✓                                  |
| Hard cut (ch1)           | ✗                              | ✓ relay in the USB-C VBUS          |
| USB-C cable splice       | not needed                     | needed                             |
| Pico power               | Pi 5 header 5V (pin 2), GND (pin 6) | hot side of the splice (always on) |
| Relay module             | 2-channel, only ch2 used       | 2-channel, both used               |

Build B is the default and what `config.py` ships as. Build A exists
because ch2 alone gives you the graceful restart path with nothing but a
relay module and jumpers — useful to start before the cable arrives, and a
complete product if you decide you never want a hard cut.

**Pi 5 facts this relies on** (verified against the Pi 5 documentation):

- J2 is a 2-pad footprint for an external power button next to the USB-C
  power port (unpopulated — solder a 2-pin header on, or wires directly).
- Short press while running = clean shutdown (OS Lite; desktop needs a
  double-press). Short press while off = power on.
- Hold ~5 s = PMIC-level force-off — works even when the OS is frozen.
- The Pi 5's 5 V header pin stays powered whenever the PSU is connected
  (the input rail feeds the PMIC standby) — this is what keeps the Pico
  alive in Build A while the Pi is "off". **Verify with a meter during
  bring-up** before trusting it.
- No RUN pin on the Pi 5; J2 is the only external control point.

## Architecture

```
            you (phone/laptop, anywhere)
                  │  https://pireset.<sub>.workers.dev
                  ▼
        ┌─ Cloudflare Worker + DO mailbox ┐      LAN HTTP (bench/testing)
        │  POST /cmd  queue a command     │◄────────────────────────┐
        │  POST /poll Pico polls + acks    │                        │
        │  GET  /status, /ui              │                        │
        └────────────┬────────────────────┘                        │
                       ▲ every ~10 s over HTTPS                    │
        ┌──────────────┴─ Pico W ──────────────────────────────────┴──┐
        │  GP18 ─► relay ch1 IN     GP19 ─► relay ch2 IN               │
        │  probe: TCP connect to Pi:22, read SSH banner                │
        └───────┬───────────────────────────────────┬─────────────────┘
                │ ch1: COM←hot VBUS, NC→VBUS out     │ ch2: COM+NO → J2 pads
                ▼                                   ▼
        Pi 5 USB-C power port                Pi 5 power-button input
```

### Fail-safe principle (most important detail in this document)

- **ch1 is wired through the NC contact**: coil de-energized = power flows
  to the server. The firmware constructs GP18 already at the de-energized
  level at boot, so any crash, hang (WDT reset), reflash, or power loss
  leaves the server running.
- **ch2 idle = button not pressed** (NO contact open). Nothing happens
  unless commanded; a dead Pico is a finger never placed on the button.
- The 30 s hardware watchdog turns a hung firmware into a clean reset,
  which by the two rules above cannot disturb the server.

The controller must never sit downstream of its own switch: in Build B the
Pico and the relay coil supply tap the **hot side** (input half of the
USB-C splice).

## Hardware details

### Relay module (2-channel)

Standard opto-isolated 2-channel 5 V relay module (2× Songle
`SRD-05VDC-SL-C` class), contacts ≥10 A / 30 V DC — far beyond the 5.1 V /
5 A they will ever see.

- ch1: COM ← hot-side VBUS, **NC** → VBUS out to the Pi. Contact drop
  should be ~20–30 mΩ → ~4.95 V at the Pi under full 5 A load (Pi warns
  below ~4.7 V). **Measure during bring-up**; a module that measures high
  gets replaced.
- ch2: COM + NO → the two J2 pads (a relay contact is electrically
  identical to a pushbutton; order irrelevant).

A MOSFET high-side switch was considered for ch1 (silent, no wear) and
rejected: needs ≤10 mΩ Rds(on) and careful gate drive for no real benefit.

### 3.3 V trigger compatibility (the classic gotcha)

The blue opto modules are designed for 5 V logic; Pico GPIO is 3.3 V.
Three safe options, in order of preference:

1. **Module advertised as 3.3-V-logic compatible** (transistor input
   stage). `VCC`→hot 5 V, `GND`→common, `IN1`←GP18, `IN2`←GP19.
   Low-level trigger → `RELAY_ACTIVE_LOW = True` (same for the button
   flag on the same board).
2. **Opto module with a 3-pin `VCC`/`JD-VCC` header**: remove the jumper.
   `VCC` ← Pico `3V3(OUT)` (pin 36, input stage 3.3 V-safe), `JD-VCC` ←
   hot 5 V (coil supply). `RELAY_ACTIVE_LOW = True`.
3. **Any module, buffered through a 2N7000** per channel: gate ← GP18/19
   (100 Ω series), drain → module IN, source → GND. Active level
   inverts → `RELAY_ACTIVE_LOW = False` (and `BUTTON_ACTIVE_LOW = False`).

Verify with a multimeter **before the Pi is ever attached**: module
powered, inputs idle → continuity COM↔NC on ch1, COM open on ch2; driving
`IN1` low clicks ch1 to NO; driving `IN2` low closes ch2.

### USB-C splice (Build B only)

Buy a **100 W / 5 A-rated USB-C extension cable** (male plug → female
socket, data + CC pass-through; listing must say 100 W and "supports
data"). Cut it in the middle:

- Female-socket half receives the official 27 W PSU plug. Its VBUS is the
  **always-hot** rail: taps for Pico `VSYS`, relay coil supply, ch1 COM.
- Male-plug half goes into the Pi's power port. Its VBUS comes from the
  ch1 **NC** contact.
- Cut **all** VBUS conductors (100 W cables parallel several); all route
  through the same relay contact. Leave GND, CC1/CC2, D±, SBU intact —
  the CC lines are how the Pi negotiates 5 A.
- Keep added runs short, ≥20 AWG, soldered, heatshrunk. Molded connectors
  stay untouched, so the cable's own ratings carry through.

### Pico W connections

| Pico pin | Signal   | Connects to                                        |
|----------|----------|----------------------------------------------------|
| 39 VSYS  | 5 V in   | Build B: hot-side VBUS · Build A: Pi header pin 2   |
| 38 GND   | ground   | common (cable GND / Pi header pin 6 / module GND)  |
| 24 GP18  | ch1 IN   | relay module IN1 (hard cut)                        |
| 25 GP19  | ch2 IN   | relay module IN2 (button)                          |
| 36 3V3   | 3.3 V    | module `VCC` (option 2 wiring only)                |

`VSYS` accepts up to 5.5 V. You can flash over USB while VSYS is powered
(the board ORs the supplies). Pico W + WiFi ≈ under 200 mA, both coils
~150 mA briefly — negligible against the 5 A budget.

LED: solid = WiFi connected, off = not. Fast blink forever = `config.py`
missing/broken (both channels held idle). Slow blink = no hardware
channel enabled in config.

## Graceful restart — how it works

Firmware runs a small state machine (`job_tick()`) inside the server loop,
so `/status` stays live while a job is in flight:

```
restart:  probe ─┬─ up ──► tap (clean shutdown) ─► wait sshd drops ─► settle ─► tap (power on) ─► wait sshd up ─► done
                   └─ down ─► straight to the hard path
off:      probe up ─► tap ─► wait sshd drops ─► done
```

**Escalation** (only when a step stalls; one graceful try, then hard):

- Shutdown not confirmed within `SHUTDOWN_TIMEOUT_S` (90 s) → Build B:
  relay hard cycle; Build A: 10 s button hold (PMIC force-off).
- Boot not confirmed (sshd answering) within `BOOT_TIMEOUT_S` (180 s) →
  one more hard attempt (`MAX_BOOT_ATTEMPTS = 2`), then give up and say so
  in `last_action`.

**Liveness probe**: TCP connect to `PROBE_HOST:22` and read the SSH
banner — a banner proves sshd's userspace is alive, not just the kernel
accepting SYNs. Connect-refused/timeout = "down"; **DNS failure =
"unknown", and unknown always takes the graceful path** — a Pico-side
resolution hiccup can never hard-cycle a healthy server. A 10 s result
cache keeps probe cost trivial.

All timings are `config.py` knobs.

## Cloud relay — design

`worker/` is a Cloudflare Worker + **Durable Object** mailbox. Why a DO
and not Workers KV: KV is eventually consistent (up to ~60 s propagation)
which would make command delivery laggy and nondeterministic; a DO is
strongly consistent — a command queued now is visible to the very next
poll. Free-tier numbers comfortably cover a 10 s poll cadence.

- You → Worker: `GET or POST /cmd?tok=..&action=on|off|cycle|restart[&secs=]`
  (a POST body of `{action, secs}` JSON also works), or the phone-friendly
  `GET /ui?tok=..` page.
- Worker → Pico: command stored in the DO; the Pico's next `POST /poll`
  delivers it; the Pico acks it on the following poll (ack = "received
  and acted on", not "job finished" — watch `/status` for job progress).
- Undelivered commands expire after 2 minutes (safety net if the Pico is
  down), logged as `expired`.
- Pico backs off 10 s → 60 s (×2…×6) while polls keep failing; LAN
  control is never affected by a cloud outage.
- `CLOUD_HOST` unset (placeholder) → the firmware automatically runs
  LAN-only until you deploy and configure it.

**Security posture (deliberate):** one shared token in the URL, checked
with a timing-safe compare, is the whole model — worst case anyone who
learns it can reboot your server, which you deemed acceptable. Two notes:

- The repo is **public, so the token never lives in it.**
  `firmware/config.py` ships `TOKEN = ""` and the firmware **fails
  closed** (every request 403, cloud relay disabled) until you set your
  own; the deployed Worker reads it as a **Cloudflare secret** that CI
  uploads from the GitHub secret `TOKEN`; local tests read the
  gitignored `worker/.dev.vars`. One value, three places, none
  committed.
- The Pico has no CA bundle in RAM, so TLS server certificates are **not
  verified** — a network-level MITM could impersonate the Worker. The
  threat model accepts this; to harden later, embed a pinned cert/CA.

## Failure modes

| Failure                        | Result                                                       |
|--------------------------------|--------------------------------------------------------------|
| Pico firmware hangs            | WDT (30 s) resets it; coils de-energize during reset; server ON, button released |
| Pico loses power               | ch1 open via NC → server ON (Build A: Pico dead, nothing happens) |
| Pico reflashed / rebooted      | GPIOs go to inputs at boot; module pull-ups hold both idle   |
| WiFi/router down               | Server unaffected; remote control unreachable until WiFi returns |
| Internet down                  | Same — LAN control still works                               |
| Cloudflare/Worker down         | Pico backs off and keeps trying; LAN control unaffected; commands issued during the outage are lost |
| Pico offline when you command  | Command expires after 2 min; re-issue                        |
| Relay coil fails open          | NC stays closed → server ON (cutting no longer works)       |
| ch1 contacts weld closed       | Hard cut fails silently (~impossible at 5 V DC); `power` would read "off" while VBUS flows — no voltage sensing in this build |
| OS frozen                      | Graceful tap ignored → escalation path (hard cycle / PMIC hold) |
| Pico DNS fails                 | Probe = "unknown" → graceful path only; cloud poll fails → backoff |

## Bring-up & test plan (do in this order)

0. **Relay module alone, multimeter only**: continuity and polarity per
   the "3.3 V trigger" section. Nothing else connected.
1. **Bench, Pico on USB power, relay module on a bench supply**: flash
   firmware, check the boot log shows both channels idle — meter must
   read ch1 COM↔NC closed and ch2 COM↔NO open, LEDs/relay silent.
2. **Bench, dummy load** (PSU → splice → USB power meter or old phone):
   exercise the LAN API — `/status`, `/on`, `/off?hard=1`, `/cycle`,
   `/restart`. For the graceful walk, point `PROBE_HOST` at a bench
   machine's sshd and watch the whole state machine in `/status`.
3. **Fail-safe test**: with the output held off (`/off?hard=1`), pull the
   Pico's power tap — the load must come back ON. Repeat mid-`/cycle`.
4. **J2, Pi 5 on the bench** (not yet in service): meter across ch2
   COM/NO idle (open) and "pressed" (closed). Then wire to J2, confirm
   `/restart` performs a clean shutdown and wake on a healthy Pi.
5. **In service (Build B)**: attach the Pi 5, verify ≥4.9 V at the output
   under load (`vcgencmd get_throttled` clean), soak an hour.
6. **Cloud**: deploy `worker/` (see `firmware/README.md`), set
   `CLOUD_HOST`, confirm `/ui` and commands from a phone on cellular.
7. **WiFi resilience**: reboot the router; the Pico must rejoin and the
   cloud poll must resume.

## Known limitations (accepted)

- Hard cuts remain available and used on escalation: SD-card boots carry
  filesystem-corruption risk (ext4 journaling usually recovers; SSD/NVMe
  boot or good backups are the real mitigation).
- Remote liveness is "is sshd answering" — that is all `server: up` means.
- A MITM on the Pico↔Worker path can power-cycle the server (see above).
- Mailbox semantics: a new command overwrites an undelivered older one
  (last command wins); ack ≠ job complete.
- Build A cannot hard-cut: a wedged PMIC (rare) means physically
  unplugging.

## Out of scope for v1

- Automatic watchdog *action* (the firmware already probes; acting on
  failure without you asking was declined — say the word and it's a
  5-line change).
- 3D-printed enclosure (CAD on request).
- Output voltage/current telemetry (INA219 + GP26/ADC).
