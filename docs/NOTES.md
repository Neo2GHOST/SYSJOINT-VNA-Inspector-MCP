# Technical notes

## Verified (2026-11-23, firmware 0.5.1, port 1 open)

Through the MCP stdio interface, on the real device:

- `get_status`, `set_sweep`, `measure` (101 to 1001 points, averaging, from a paused sweep), `get_points`, `save_file`,
  `sweep_control`, `set_marker`, and the refusal of unconfirmed actions.
- S11 of 5.0 to 6.3 GHz agrees with the same part of a 0.4 to 6.3 GHz sweep, so data and frequencies belong together.
- On the console: `pause` freezes the buffer; `cal off` / `cal on` switch the correction.

**Not verified:** S21 with a DUT, distance to fault on a real cable (tested with synthetic data), `recall_slot`,
`save_slot`, and the calibration tools (they would have changed the user's calibration), absolute accuracy.

## Firmware quirks

- **`scan` returns old data:** it prints the previous buffer, labelled with the new frequencies. Values of 0.4-6.3 GHz
  and 1-2 GHz were identical digit by digit. It seems right only if the range does not change.
- After `sweep` the buffer also keeps the old data (truncated or extended) with new frequencies until a sweep is complete.
- The buffer is published as a whole at the end of a sweep, then corrected in place. For about 0.1 s the **end of the array
  is uncorrected**; `data` read in that moment mixes corrected and raw points.
- Method used here: wait for two new sweeps, 0.3 s, `pause`, read S11 and S21 twice until nothing changes, `resume`.
- Outside the calibrated range the data are wrong without a warning: an open port gives about 1.0 at +92 degrees at 1 MHz
  with a calibration that starts at 400 MHz.
- `cal` without argument lists the measured standards; the same list is shown with the correction on and off.
- Points: 101 to 1001 (`scan` mentions 11, `sweep` refuses less than 101).
- Wrong settings are silently clipped or half-applied (`sweep 2G 1G` gives 1G to 1G, 7 GHz becomes 6.3 GHz).
- `sweep points` (in the manual) does not exist. Commands `capture`, `vbat`, `scan_mask`, power and bandwidth neither.
- A marker keeps its index, not its frequency; with fewer points it is moved for good.
- `info` states 6 GHz, but 6.3 GHz is accepted and measured.
- Sweep times seen (with the settings of that day): 0.4 s for 101 points, 0.8 s for 201, 4 s for 1001.

A newer firmware exists (sysjoint.com lists 0.7.x). It may behave differently; repeat the checks above after an update.

Source: https://chelegance.github.io/WIKI/METER/SV6301A/CLG_SV6301A%20Handheld%20Vector%20Network%20Analyzer%20User%20Manual%20V1.0.pdf
