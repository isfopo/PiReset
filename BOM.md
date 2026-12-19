# PiReset Bill of Materials

## Needed now (button-only build)

| # | Item | Spec / selection notes | Est. |
|---|------|------------------------|------|
| 1 | Raspberry Pi Pico W | already on hand | $0 |
| 2 | **2-channel** relay module | 5 V coils (2× Songle SRD-05VDC-SL-C class), contacts ≥10 A / 30 V DC. ch2 = power button (J2 pads). **ch1 is unused for now but deliberately included** — the hard-cut upgrade (DESIGN.md → "Next steps: Build B") is then just the cable splice plus a config flip, no parts to swap. **Preferred:** one advertised as 3.3-V-logic compatible. Otherwise see DESIGN.md § "3.3 V trigger compatibility" for the JD-VCC trick or a 2N7000 buffer | $3–6 |
| 3 | 2-pin 2.54 mm header + jumper wires (or thin wire) | for the Pi 5's J2 power-button pads — solder header to J2, jumpers to relay ch2 COM/NO | $2 |
| 4 | Hookup wire | thin jumpers for now (≥20 AWG only matters for the Build B VBUS runs) | $3 |
| 5 | Solder, flux, heatshrink | J2 header + jumpers | $4 |
| 6 | Perfboard or small project box | anything non-metallic (WiFi antenna!) | $5 |

## Later — the Build B hard-cut upgrade

Nothing here is needed to start; listed so the relay-module choice above
stays upgrade-proof.

| Item | Spec / selection notes | Est. |
|------|------------------------|------|
| USB-C extension cable | **100 W / 5 A rated**, male plug → female socket, data + CC pass-through ("supports data / 100W" in the listing). This is the pass-through we splice VBUS into | $6–12 |

## Optional (bench)

| Item | Purpose | Est. |
|------|---------|------|
| 2× 2N7000 + 2× 100 Ω | fallback trigger buffers if the relay module turns out 5-V-input-only (one pair per channel) | $1 |
| USB power meter (inline tester) | bench bring-up with a dummy load (mainly for the Build B splice) | $8 |
| micro-USB data cable | flashing + bench power during bring-up (skip if you have one) | $3 |

Totals: to start (button-only) **~$17–20**; the Build B upgrade adds the
cable (**~$23–32** all-in) — beyond the Pico you already own (optional
bench items not counted).

Sourcing note: the relay module and the later cable are the two where a
bad pick causes grief. For the relay module, avoid listings that don't
state trigger logic or that are 12 V coil. For the cable, anything not
rated 5 A will cook at full Pi 5 load — it must say 100 W (or 20 V/5 A)
**and** support data.
