# PiReset Bill of Materials

| # | Item | Spec / selection notes | Est. |
|---|------|------------------------|------|
| 1 | Raspberry Pi Pico W | already on hand | $0 |
| 2 | **2-channel** relay module | 5 V coils (2× Songle SRD-05VDC-SL-C class), contacts ≥10 A / 30 V DC. ch1 = hard cut (USB-C VBUS), ch2 = power button (J2 pads). **Preferred:** one advertised as 3.3-V-logic compatible. Otherwise see DESIGN.md § "3.3 V trigger compatibility" for the JD-VCC trick or a 2N7000 buffer | $3–6 |
| 3 | USB-C extension cable *(Build B only)* | **100 W / 5 A rated**, male plug → female socket, data + CC pass-through ("supports data / 100W" in the listing). This is the pass-through we splice VBUS into. Build A skips this entirely | $6–12 |
| 4 | 2-pin 2.54 mm header + jumper wires (or thin wire) | for the Pi 5's J2 power-button pads — solder header to J2, jumpers to relay ch2 COM/NO | $2 |
| 5 | Hookup wire | ≥20 AWG for VBUS runs, plus thin jumpers | $3 |
| 6 | Solder, flux, heatshrink | splice quality matters at 5 A | $4 |
| 7 | Perfboard or small project box | anything non-metallic (WiFi antenna!) | $5 |

**Optional**

| Item | Purpose | Est. |
|------|---------|------|
| 2N7000 + 100 Ω ×2 | fallback trigger buffers if the relay module turns out 5-V-input-only (one per channel) | $1 |
| USB power meter (inline tester) | bench bring-up with a dummy load before the Pi is attached | $8 |

Totals: Build A (graceful only, no splice) **~$12–17**; Build B (full)
**~$20–25** — beyond the Pico you already own.

Sourcing note: items 2 and 3 are the two where a bad pick causes grief.
For the relay module, avoid listings that don't state trigger logic or
that are 12 V coil. For the cable, anything not rated 5 A will cook at
full Pi 5 load — it must say 100 W (or 20 V/5 A) **and** support data.
