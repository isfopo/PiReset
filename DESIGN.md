# PiReset — Remote Power Controller for Raspberry Pi 5

A Raspberry Pi Pico W that can reboot a headless Pi 5 server from anywhere
on the internet. It presses the Pi 5's external power-button pads through
a relay: clean shutdown, wake, and PMIC-level force-off — all in hardware.
The Pi runs **no extra software** and has **no data link** to this device.

A second relay channel (ch1) is wired to the Pico but unused for now,
reserved for the hard 5 V power-cut upgrade — see "Next steps: Build B"
at the end of this document.

## Locked decisions

| Decision        | Choice                                                      |
|-----------------|-------------------------------------------------------------|
| Controller      | Raspberry Pi Pico W (on hand), MicroPython                  |
| ch2 — graceful  | Relay bridges the Pi 5's **J2 external power-button pads**  |
| ch1 — hard cut  | Reserved for the Build B upgrade (next steps); the 2-channel module is already in place |
| Pi-side changes | None — no software, no data lines, no GPIO handshake         |
| Remote trigger   | Cloudflare Worker "mailbox" (`worker/`), Pico polls over HTTPS every ~10 s |
| Local trigger   | Plain HTTP on the LAN (port 80) — kept for bench use        |

## The build (button-only)

Earlier notes call this "Build A"; the hard-cut upgrade is "Build B".

- **ch2** bridges the J2 pads through the relay's **NO** contact: coil
  de-energized = button not pressed. A short press while running = clean
  shutdown; a short press while off = power on; a ~5 s hold = PMIC-level
  force-off, which works even when the OS is frozen.
- **ch1** (GP18 → IN1) is wired to the module but its contacts stay
  unconnected. The 2-channel module is deliberate: the upgrade is a
  USB-C splice plus flipping `RELAY_POWER_ENABLED = True` — no parts to
  swap, no firmware rewrite.
- **Pico power**: the Pi 5's GPIO header — 5 V (pin 2) and GND (pin 6).
  No USB-C cable is modified in this build.

**Pi 5 facts this relies on** (verified against the Pi 5 documentation):

- J2 is a 2-pad footprint for an external power button next to the USB-C
  power port (unpopulated — solder a 2-pin header on, or wires directly).
- Short press while running = clean shutdown (OS Lite; desktop needs a
  double-press). Short press while off = power on.
- Hold ~5 s = PMIC-level force-off — works even when the OS is frozen.
- The Pi 5's 5 V header pin stays powered whenever the PSU is connected
  (the input rail feeds the PMIC standby) — this is what keeps the Pico
  alive while the Pi is "off". **Verify with a meter during bring-up**
  before trusting it.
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
        │  GP19 ─► relay ch2 IN (button)   GP18/ch1: reserved for B   │
        │  probe: TCP connect to Pi:22, read SSH banner                │
        │  powered from Pi 5 header 5V (pin 2) + GND (pin 6)           │
        └───────────────────────┬─────────────────────────────────────┘
                                │ ch2: COM+NO → J2 pads
                                ▼
                    Pi 5 power-button input
```

### Fail-safe principle (most important detail in this document)

- **ch2 idle = button not pressed** (NO contact open). Nothing happens
  unless commanded; a dead Pico is a finger never placed on the button.
- The output pin is constructed already at its idle level at boot, so
  any crash, hang, reflash, or power loss leaves the button released.
- The 30 s hardware watchdog turns a hung firmware into a clean reset,
  which by the rules above cannot disturb the server.

The Build B upgrade adds the matching ch1 rule — NC contact, coil
de-energized = server ON — detailed in the next-steps section.

## Hardware details

### Relay module (2-channel)

Standard opto-isolated 2-channel 5 V relay module (2× Songle
`SRD-05VDC-SL-C` class), contacts ≥10 A / 30 V DC — far beyond anything
they will see: ch2 only ever bridges the J2 sense pads, and ch1 in
Build B would see 5.1 V / 5 A.

- ch2: COM + NO → the two J2 pads (a relay contact is electrically
  identical to a pushbutton; order irrelevant).
- ch1: contacts unconnected in this build; reserved for Build B.

### 3.3 V trigger compatibility (the classic gotcha)

The blue opto modules are designed for 5 V logic; Pico GPIO is 3.3 V.
Three safe options, in order of preference:

1. **Module advertised as 3.3-V-logic compatible** (transistor input
   stage). `VCC`→5 V rail (same one feeding `VSYS`), `GND`→common,
   `IN1`←GP18, `IN2`←GP19. Low-level trigger → `RELAY_ACTIVE_LOW = True`
   (same for the button flag on the same board).
2. **Opto module with a 3-pin `VCC`/`JD-VCC` header**: remove the jumper.
   `VCC` ← Pico `3V3(OUT)` (pin 36, input stage 3.3 V-safe), `JD-VCC` ←
   5 V (coil supply). `RELAY_ACTIVE_LOW = True`.
3. **Any module, buffered through a 2N7000** per channel: gate ← GP18/19
   (100 Ω series), drain → module IN, source → GND. Active level
   inverts → `RELAY_ACTIVE_LOW = False` (and `BUTTON_ACTIVE_LOW = False`).

Verify with a multimeter **before the Pi is ever attached**: module
powered, inputs idle → continuity COM↔NC on ch1, COM open on ch2; driving
`IN1` low clicks ch1 to NO; driving `IN2` low closes ch2.

### Pico W connections

| Pico pin | Signal   | Connects to                                        |
|----------|----------|----------------------------------------------------|
| 39 VSYS  | 5 V in   | Pi 5 header pin 2 (5 V) — Build B: hot side of the splice |
| 38 GND   | ground   | common (Pi header pin 6 / module GND; Build B adds cable GND) |
| 24 GP18  | ch1 IN   | relay module IN1 (reserved for Build B)            |
| 25 GP19  | ch2 IN   | relay module IN2 (button)                          |
| 36 3V3   | 3.3 V    | module `VCC` (option 2 wiring only)                |

`VSYS` accepts up to 5.5 V. You can flash over USB while VSYS is powered
(the board ORs the supplies). Pico W + WiFi ≈ under 200 mA, the driven
coil ~75 mA briefly — negligible against the PSU's 5 A budget.

LED: solid = WiFi connected, off = not. Fast blink forever = `config.py`
missing/broken (both channels held idle). Slow blink = no hardware
channel enabled in config.

## Graceful restart — how it works

Firmware runs a small state machine (`job_tick()`) inside the server loop,
so `/status` stays live while a job is in flight:

```
restart:  probe ─┬─ up ──► tap (clean shutdown) ─► wait sshd drops ─► settle ─► tap (power on) ─► wait sshd up ─► done
                   └─ down ─► straight to force-off + wake
off:      probe up ─► tap ─► wait sshd drops ─► done
```

**Escalation** (only when a step stalls; one graceful try, then hard):

- Shutdown not confirmed within `SHUTDOWN_TIMEOUT_S` (90 s) → 10 s
  button hold (PMIC force-off), then the wake tap. With Build B: a
  relay hard cycle instead.
- Boot not confirmed (sshd answering) within `BOOT_TIMEOUT_S` (180 s) →
  one more hard attempt (`MAX_BOOT_ATTEMPTS = 2`), then give up and say
  so in `last_action`.

**Liveness probe**: TCP connect to `PROBE_HOST:22` and read the SSH
banner — a banner proves sshd's userspace is alive, not just the kernel
accepting SYNs. Connect-refused/timeout = "down"; **DNS failure =
"unknown", and unknown always takes the graceful path** — a Pico-side
resolution hiccup can never force-off a healthy server. A 10 s result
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
| Pico firmware hangs            | WDT (30 s) resets it; GPIOs return to inputs, module pull-ups hold the button released; server unaffected |
| Pico loses power               | Pico dead = finger never on the button; server keeps running |
| Pico reflashed / rebooted      | GPIOs go to inputs at boot; module pull-ups hold both idle   |
| WiFi/router down               | Server unaffected; remote control unreachable until WiFi returns |
| Internet down                  | Same — LAN control still works                               |
| Cloudflare/Worker down         | Pico backs off and keeps trying; LAN control unaffected; commands issued during the outage are lost |
| Pico offline when you command  | Command expires after 2 min; re-issue                        |
| ch2 relay coil fails open      | Graceful control lost; server unaffected (button never pressed) |
| OS frozen                      | Graceful tap ignored → escalation: 10 s PMIC force-off       |
| Pico DNS fails                 | Probe = "unknown" → graceful path only; cloud poll fails → backoff |

Build B adds two more rows — see the next-steps section.

## Bring-up & test plan (do in this order)

0. **Relay module alone, multimeter only**: continuity and polarity per
   the "3.3 V trigger" section. Nothing else connected.
1. **Bench, Pico on USB power**: flash firmware, check the boot log shows
   the channel idle — meter must read ch2 COM↔NO open, relay silent.
2. **Bench, LAN API**: exercise `/status`, `/on`, `/restart`; `/cycle`
   and `/off?hard=1` must answer 400 (no relay channel — correct for
   this build). For the graceful walk, point `PROBE_HOST` at a bench
   machine's sshd and watch the whole state machine in `/status`.
3. **Fail-safe test**: kill the Pico's power mid-job (mid button-hold is
   the sharpest case) — the relay must release instantly and the server
   must be unaffected. (Build B adds the output-side version: pull the
   Pico's power while the load is held off — load must come back ON.)
4. **J2, Pi 5 on the bench** (not yet in service): meter across ch2
   COM/NO idle (open) and "pressed" (closed). Then wire to J2, confirm
   `/restart` performs a clean shutdown and wake on a healthy Pi.
5. **In service**: attach the Pi 5 on its own unmodified PSU, soak an
   hour — `/restart` end-to-end, LED solid, probe up.
6. **Cloud**: deploy `worker/` (see `firmware/README.md`), set
   `CLOUD_HOST`, confirm `/ui` and commands from a phone on cellular.
7. **WiFi resilience**: reboot the router; the Pico must rejoin and the
   cloud poll must resume.

## Known limitations (accepted)

- Escalation is a 10 s PMIC force-off: power is cut without OS sync, so
  SD-card boots carry filesystem-corruption risk (ext4 journaling usually
  recovers; SSD/NVMe boot or good backups are the real mitigation).
- A wedged PMIC (rare) ignores even the 5 s hold — this build has nothing
  harder; physically unplugging is the fallback (Build B's relay cut is
  exactly that, remotely).
- Remote liveness is "is sshd answering" — that is all `server: up` means.
- A MITM on the Pico↔Worker path can power-cycle the server (see above).
- Mailbox semantics: a new command overwrites an undelivered older one
  (last command wins); ack ≠ job complete.

## Out of scope for v1

- Automatic watchdog *action* (the firmware already probes; acting on
  failure without you asking was declined — say the word and it's a
  5-line change).
- 3D-printed enclosure (CAD on request).
- Output voltage/current telemetry (INA219 + GP26/ADC).

## Next steps: Build B — the hard power cut

The planned upgrade puts ch1's contacts in the Pi's USB-C power line:
remote hard off/cycle that works even when the PMIC and OS are both
wedged, and escalation upgrades from the 10 s PMIC hold to a relay power
cycle. Everything else in this document stays as-is.

It is cheap by design: the 2-channel module and the GP18→IN1 wiring are
already in place. The upgrade is one purchased cable, the splice, moving
the Pico's power tap, and flipping `RELAY_POWER_ENABLED = True` in
`config.py` — after which `/cycle`, `/off?hard=1`, and the cloud `cycle`
action go live (they answer 400 / ack-as-failed until then).

**Extra part**: a **100 W / 5 A-rated USB-C extension cable** (male plug
→ female socket, data + CC pass-through; the listing must say 100 W and
"supports data").

### USB-C splice

Cut the extension cable in the middle:

- Female-socket half receives the official 27 W PSU plug. Its VBUS is the
  **always-hot** rail: taps for Pico `VSYS`, relay coil supply, ch1 COM.
- Male-plug half goes into the Pi's power port. Its VBUS comes from the
  ch1 **NC** contact.
- Cut **all** VBUS conductors (100 W cables parallel several); all route
  through the same relay contact. Leave GND, CC1/CC2, D±, SBU intact —
  the CC lines are how the Pi negotiates 5 A.
- Keep added runs short, ≥20 AWG, soldered, heatshrunk. Molded connectors
  stay untouched, so the cable's own ratings carry through.

### Fail-safe rules that come with it

- **ch1 is wired through the NC contact**: coil de-energized = power
  flows to the server. GP18 is constructed at the de-energized level at
  boot, so any crash, hang (WDT reset), reflash, or power loss leaves
  the server running.
- **The controller must never sit downstream of its own switch**: the
  Pico `VSYS` and the relay coil supply tap the **hot side** (input half
  of the splice), so the Pico can always restore power.

### Verify before trusting it

- Contact drop should be ~20–30 mΩ → ~4.95 V at the Pi under full 5 A
  load (Pi warns below ~4.7 V). Measure during bring-up; a module that
  measures high gets replaced. (A MOSFET high-side switch was considered
  for ch1 — silent, no wear — and rejected: needs ≤10 mΩ Rds(on) and
  careful gate drive for no real benefit.)
- Bench with a dummy load (PSU → splice → USB power meter or old phone):
  exercise `/cycle` and `/off?hard=1`, then the fail-safe test — with the
  output held off, pull the Pico's power tap; the load must come back ON.
  Repeat mid-`/cycle`.
- In service: verify ≥4.9 V at the output under load
  (`vcgencmd get_throttled` clean), soak an hour.

### Failure modes it adds

| Failure                        | Result                                                       |
|--------------------------------|--------------------------------------------------------------|
| ch1 relay coil fails open      | NC stays closed → server ON (hard cut no longer works)      |
| ch1 contacts weld closed       | Hard cut fails silently (~impossible at 5 V DC); `power` would read "off" while VBUS flows — no voltage sensing in this build |
