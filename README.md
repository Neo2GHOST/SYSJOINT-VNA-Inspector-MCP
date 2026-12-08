# SYSJOINT VNA Inspector MCP — AI control of SYSJOINT SV-series handheld vector network analyzers

<p align="center">
  <img src="docs/images/sysjoint-sv6301a.jpg" alt="SYSJOINT SV6301A handheld vector network analyzer (1 MHz – 6.3 GHz)" width="720">
</p>

<p align="center"><sub>SYSJOINT SV6301A handheld vector network analyzer (1 MHz – 6.3 GHz) — the instrument this server was developed and tested on. Photo: Neo2GHOST.</sub></p>

**VNA Inspector** is a [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server that lets an AI
assistant measure with a **SYSJOINT SV6301A** handheld vector network analyzer (1 MHz – 6.3 GHz, 101–1001 points) over
its USB serial console.

What it offers:

- **Measure** S11 (reflection) and S21 (transmission): a compact summary (best match, dips with VSWR and
  impedance, bands below a VSWR limit; S21 maximum, bandwidth and loaded Q) comes back to the AI, the full data stays available.
- **Analyse**: point readout (`get_points`), **distance-to-fault** for cables, Touchstone / CSV export (`save_file`).
- **Calibrate** with open / short / load (+ thru for S21) standards (`cal_start` → `cal_measure_standard` → `cal_finish`), recall calibrations from
  save slots, markers and sweep settings.
- **Firmware-aware**: waits for complete sweeps, refuses raw commands that return stale data on this firmware, and
  warns that the device reports neither the correction state nor the calibrated range.

Verification status and firmware quirks: [docs/NOTES.md](docs/NOTES.md).

## Compatible instruments

| Instrument | Status |
|---|---|
| **SYSJOINT SV6301A** (1 MHz – 6.3 GHz, firmware 0.5.1) | ✅ **Verified** |
| SYSJOINT SV6301A with newer firmware (0.7.x) | ⚠️ Untested — re-check the quirks listed in docs/NOTES.md |
| SYSJOINT SV4401A (50 kHz – 4.4 GHz, 7" touchscreen) | ⚠️ Untested / needs work — similar console; the server checks for an SV6301A and its frequency limits |
| SYSJOINT NanoVNA-F V2, NanoVNA-F V3 | ⚠️ Untested / needs work — NanoVNA-style `ch>` console, command set differs in details |

Untested instruments are listed because they share the same protocol or SCPI command set. Reports and pull requests from owners of these instruments are welcome.

---

## Technical documentation (SV6301A MCP server)

MCP server that lets an AI assistant control a SYSJOINT **SV6301A** handheld vector network analyzer (1 MHz to 6.3 GHz)
over USB serial.

| Item | Value |
|---|---|
| Instrument | SV6301A, firmware 0.5.1 (build Sep 25 2023) |
| Port | STM32 virtual COM port 0483:5740, found automatically (`SV_PORT=auto`) or set, e.g. `SV_PORT=COM7` |
| Runtime | project virtual environment `.venv` |

## Installation

```sh
cd "C:\path\to\SYSJOINT-VNA-Inspector-MCP"
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
claude mcp add --scope user sv6301a -e SV_PORT=auto -- "C:\path\to\SYSJOINT-VNA-Inspector-MCP\.venv\Scripts\python.exe" -m sv6301a_mcp
```

Other MCP clients: see [config/mcp.example.json](config/mcp.example.json). Restart the client after code changes.
The port is open only during a call, so NanoVNA-Saver can be used in between (not at the same time).

## Safety

- Port 1 emits RF (-40 to -10 dBm) whenever the device is on. No DC and no strong signals into the ports.
- **Calibration:** the device reports neither whether correction is on nor the calibrated range. Outside that range its
  data are wrong without any warning.
- Saving to a slot, recalling a slot, starting a calibration and state-changing raw commands need `user_confirmed`.
- Local files are never overwritten unless `overwrite=true`.

## Tools

| Area | Tools |
|---|---|
| Status | `get_status`, `list_ports` |
| Measuring | `set_sweep`, `measure`, `get_points`, `distance_to_fault`, `save_file` (.s1p, .s2p, .csv) |
| Display | `sweep_control`, `set_marker` |
| Calibration | `recall_slot`, `save_slot`, `cal_start`, `cal_measure_standard`, `cal_finish`, `set_correction` |
| Raw console | `raw_command` |

Not available by remote control on this firmware: RF power, IF bandwidth, averaging, smoothing, screenshot, battery.

## Examples

- "Measure the antenna from 400 to 500 MHz and give me the resonance and the band with VSWR below 2."
- "Measure the band-pass filter, its -3 dB bandwidth and insertion loss, and save an .s2p."
- "How long is the cable at port 1? Velocity factor 0.66."

Verification status and firmware quirks: [docs/NOTES.md](docs/NOTES.md).

## License

[MIT](LICENSE) © 2026 Neo2GHOST. Third-party trademarks and product names belong to their owners; this project is not
affiliated with or endorsed by any instrument manufacturer.
