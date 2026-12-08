"""MCP tools for the SYSJOINT SV6301A vector network analyzer."""

import functools
import os
from pathlib import Path
from typing import Literal

import numpy as np
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from . import analysis as an
from .link import LinkError, SerialLink, candidate_ports
from .vna import F_MAX, F_MIN, P_MAX, P_MIN, Measurement, Vna, VnaError

PORT = os.environ.get("SV_PORT", "auto")

mcp = MCPServer(
    name="sv6301a",
    instructions=(
        "Controls a SYSJOINT SV6301A handheld vector network analyzer (1 MHz to 6.3 GHz, 101 to 1001 points) over USB "
        f"serial (port: {PORT}). One-path instrument: port 1 = source and reflection (S11), port 2 = receiver (S21); for "
        "S22/S12 the DUT has to be turned round. Start with get_status, then measure: it returns a summary and keeps the "
        "data for get_points, distance_to_fault and save_file. Frequencies in Hz. A measurement waits for two complete "
        "sweeps (1001 points: about 8 s; longer with a narrow IF bandwidth). "
        "CALIBRATION: the device reports neither whether correction is on nor the calibrated frequency range, and data "
        "outside that range are wrong without any warning. Pass the warnings on, and recall_slot a calibration that "
        "covers the range if the user agrees. Never save to a slot without the user's consent. "
        "RF power, IF bandwidth, averaging and smoothing can be neither read nor set by remote control; the user sets "
        "them on the screen. SAFETY: port 1 emits RF (-40 to -10 dBm) whenever the device is on. No DC and no strong "
        "signals into the ports (limits are printed at the device); ask before measuring amplifiers (attenuator at port "
        "2, low source power) or antennas near transmitters."
    ),
)

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False)
CONFIG = ToolAnnotations(read_only_hint=False, destructive_hint=False)
ACTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

_vna = Vna(SerialLink(PORT))


def tool(annotations: ToolAnnotations):
    """Register a tool; every exception reaches the AI client with its real message."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            except ToolError:
                raise
            except (LinkError, VnaError, ValueError) as e:
                raise ToolError(str(e)) from e
            except Exception as e:  # noqa: BLE001
                raise ToolError(f"{type(e).__name__}: {e}") from e

        return mcp.tool(annotations=annotations)(wrapper)

    return deco


def confirm(ok: bool, what: str) -> None:
    if not ok:
        raise ToolError(f"{what} Ask the user, then call again with user_confirmed=true.")


def describe(m: Measurement) -> dict:
    return {
        "start_hz": float(m.freq[0]),
        "stop_hz": float(m.freq[-1]),
        "points": len(m.freq),
        "sweeps_averaged": m.sweeps,
        "time": m.time,
        "warnings": m.info.get("warnings", []),
    }


# ---------------------------------------------------------------------------------------------- status
@tool(READ)
def list_ports() -> dict:
    """STM32 virtual COM ports on this PC and the configured port. Does not touch the device."""
    return {"configured": PORT, "candidates": candidate_ports()}


@tool(READ)
def get_status() -> dict:
    """Model, firmware, serial number, sweep, calibration standards in RAM, markers and save/recall slots."""
    with _vna.session():
        start, stop, points = _vna.sweep()
        out = {
            "port": _vna.link.port,
            **_vna.info(),
            "firmware": " ".join(_vna.cmd("version")),
            "serial_number": " ".join(_vna.cmd("sn")),
            "sweep": {"start_hz": start, "stop_hz": stop, "points": points},
            "cal_standards_in_ram": _vna.cal_status(),
            "markers": _vna.cmd("marker"),
            "slots": _vna.slots(),
        }
    out["calibration_in_progress"] = _vna.cal_running
    out["warnings"] = _vna.warnings(start, stop)
    return out


# ---------------------------------------------------------------------------------------------- measuring
@tool(CONFIG)
def set_sweep(start_hz: float | None = None, stop_hz: float | None = None, points: int | None = None) -> dict:
    """Set the sweep (omitted values stay). 1 MHz to 6.3 GHz, 101 to 1001 points; start = stop gives zero span."""
    with _vna.session():
        start, stop, n = _vna.set_sweep(start_hz, stop_hz, points)
    return {"start_hz": start, "stop_hz": stop, "points": n, "warnings": _vna.warnings(start, stop)}


@tool(CONFIG)
def measure(
    start_hz: float | None = None,
    stop_hz: float | None = None,
    points: int | None = None,
    sweeps: int = 1,
    vswr_limit: float = 2.0,
    s21_level_db: float = 3.0,
    timeout_s: float = 120,
) -> dict:
    """Measure S11 and S21 with fresh sweeps and return a summary; the data are kept for the other tools.

    Omitted sweep values stay as they are; the new sweep stays set at the device. sweeps: complex average over that many
    sweeps (each needs two sweep times). Summary: best match, S11 dips, bands with VSWR below vswr_limit; S21 maximum,
    minimum and the band s21_level_db below the maximum (filter bandwidth, Q), group delay in that band.
    """
    if vswr_limit <= 1:
        raise ToolError("vswr_limit must be above 1")
    if not 1 <= timeout_s <= 1800:
        raise ToolError("timeout_s must be 1 to 1800")
    m = _vna.measure(start_hz, stop_hz, points, sweeps, timeout_s)
    return describe(m) | {
        "s11": an.s11_summary(m.freq, m.s11, m.s21, vswr_limit),
        "s21": an.s21_summary(m.freq, m.s21, s21_level_db),
    }


@tool(READ)
def get_points(
    frequencies_hz: list[float] | None = None,
    start_hz: float | None = None,
    stop_hz: float | None = None,
    max_points: int = 51,
) -> dict:
    """Values of the last measurement: S11 dB, VSWR, impedance R+jX, S21 dB and phase.

    Either the measured points nearest to frequencies_hz, or a list thinned out evenly to max_points (at most 1001)
    between start_hz and stop_hz. Thinning can miss narrow features; save_file writes everything.
    """
    m = _vna.need_last()
    if frequencies_hz:
        outside = [f for f in frequencies_hz if not m.freq[0] <= f <= m.freq[-1]]
        if outside:
            raise ToolError(f"Outside the measured range {m.freq[0]:.0f} to {m.freq[-1]:.0f} Hz: {outside}")
        idx = [int(np.argmin(np.abs(m.freq - f))) for f in frequencies_hz]
    else:
        lo = m.freq[0] if start_hz is None else start_hz
        hi = m.freq[-1] if stop_hz is None else stop_hz
        inside = np.nonzero((m.freq >= lo) & (m.freq <= hi))[0]
        if not len(inside):
            raise ToolError("No measured points in this range")
        n = min(max(2, min(max_points, P_MAX)), len(inside))
        idx = sorted({int(inside[k]) for k in np.linspace(0, len(inside) - 1, n).round().astype(int)})
    return describe(m) | {"data": [an.point(m.freq, m.s11, m.s21, i) for i in idx]}


@tool(READ)
def distance_to_fault(velocity_factor: float = 0.66, max_peaks: int = 8, threshold_db: float = -40) -> dict:
    """Distances of the reflections seen at port 1 in the last measurement (cable length, fault, bad connector).

    Needs a calibrated measurement over a wide span: resolution = 1.5*c*vf/span, longest distance = c*vf/(4*step). Distances
    count from the calibration plane. velocity_factor: 0.66 solid PE, 0.70 PTFE, 0.83-0.88 foam. magnitude_db is not
    corrected for the cable loss.
    """
    m = _vna.need_last()
    return describe(m) | an.distance_domain(m.freq, m.s11, velocity_factor, max(1, min(max_peaks, 50)), threshold_db)


@tool(CONFIG)
def save_file(path: str, overwrite: bool = False) -> dict:
    """Save the last measurement on this PC: .s1p (S11), .s2p (S11, S21; S12 = S22 = 0 not measured) or .csv.

    path must be absolute; the folder must exist.
    """
    m = _vna.need_last()
    p = Path(path)
    kind = p.suffix.lower()
    if kind not in (".s1p", ".s2p", ".csv"):
        raise ToolError("path must end with .s1p, .s2p or .csv")
    if not p.is_absolute() or not p.parent.is_dir():
        raise ToolError("path must be absolute and its folder must exist")
    text = file_text(m, kind)
    with p.open("w" if overwrite else "x", encoding="ascii", newline="\n") as f:
        f.write(text)
    return describe(m) | {"saved": str(p), "bytes": p.stat().st_size}


def file_text(m: Measurement, kind: str) -> str:
    rows = zip(m.freq, m.s11, m.s21)
    if kind == ".csv":
        head = ["frequency_hz,s11_re,s11_im,s21_re,s21_im,s11_db,s21_db"]
        body = [
            f"{f:.0f},{a.real:.7f},{a.imag:.7f},{b.real:.7f},{b.imag:.7f},{an.db(a):.3f},{an.db(b):.3f}"
            for f, a, b in rows
        ]
        return "\n".join(head + body) + "\n"
    head = [f"! {m.info.get('model', 'SV6301A')}, {m.time}, {m.sweeps} sweep(s) averaged"]
    head += [f"! WARNING: {w}" for w in m.info.get("warnings", [])]
    if kind == ".s1p":
        body = [f"{f:.0f} {a.real:.7f} {a.imag:.7f}" for f, a, _ in rows]
    else:
        head.append("! S12 and S22 were not measured (one-path analyzer) and are written as 0")
        body = [f"{f:.0f} {a.real:.7f} {a.imag:.7f} {b.real:.7f} {b.imag:.7f} 0 0 0 0" for f, a, b in rows]
    return "\n".join([*head, "# Hz S RI R 50", *body]) + "\n"


# ---------------------------------------------------------------------------------------------- display
@tool(CONFIG)
def sweep_control(action: Literal["pause", "resume"]) -> dict:
    """Pause or resume the sweep on the device. measure always resumes it."""
    with _vna.session():
        _vna.cmd(action)
    return {"sent": action}


@tool(CONFIG)
def set_marker(number: int, frequency_hz: float | None = None, off: bool = False) -> dict:
    """Place marker 1 to 4 on the device's screen at the sweep point nearest to frequency_hz, or switch it off."""
    if not 1 <= number <= 4:
        raise ToolError("number must be 1 to 4")
    if off == (frequency_hz is not None):
        raise ToolError("Give either frequency_hz or off=true")
    with _vna.session():
        if off:
            _vna.cmd(f"marker {number} off")
        else:
            freq = _vna.frequencies()
            if not freq[0] <= frequency_hz <= freq[-1]:
                raise ToolError(f"Outside the sweep {freq[0]:.0f} to {freq[-1]:.0f} Hz")
            _vna.cmd(f"marker {number} on")
            _vna.cmd(f"marker {number} {int(np.argmin(np.abs(freq - frequency_hz)))}")
        return {"markers": _vna.cmd("marker")}


# ---------------------------------------------------------------------------------------------- calibration
@tool(ACTIVE)
def recall_slot(slot: int, user_confirmed: bool = False) -> dict:
    """Recall calibration and settings from slot 0 to 17 (ranges: get_status).

    Replaces the settings and the calibration in RAM; one that has not been saved is lost, hence user_confirmed.
    """
    confirm(user_confirmed, "An unsaved calibration in the device would be lost.")
    out = _vna.recall(slot)
    return out | {"warnings": _vna.warnings(*out["sweep"][:2])}


@tool(ACTIVE)
def save_slot(slot: int, user_confirmed: bool = False) -> dict:
    """Save the present calibration and settings to slot 0 to 17. OVERWRITES the calibration stored there."""
    if not user_confirmed:
        with _vna.session():
            content = _vna.slots().get(slot, "unknown")
        confirm(False, f"Slot {slot} now holds '{content}', which would be overwritten for good.")
    return _vna.save(slot)


@tool(ACTIVE)
def cal_start(
    start_hz: float | None = None, stop_hz: float | None = None, points: int | None = None, user_confirmed: bool = False
) -> dict:
    """Begin a calibration over the given (or present) sweep. Clears the calibration in RAM, not the saved slots.

    Then for each standard: ask the user to connect it, cal_measure_standard; at the end cal_finish.
    """
    confirm(user_confirmed, "The calibration in the device's RAM will be cleared (saved slots stay).")
    return _vna.cal_start(start_hz, stop_hz, points)


@tool(ACTIVE)
def cal_measure_standard(
    standard: Literal["open", "short", "load", "thru"], connected: bool = False, timeout_s: float = 120
) -> dict:
    """Measure one standard: open/short/load at port 1 (or the end of its cable), thru = port 1 to port 2.

    connected=true only after the user has confirmed that this standard is connected now.
    """
    if not connected:
        raise ToolError(f"Ask the user to connect the {standard} standard, then call again with connected=true.")
    return _vna.cal_measure(standard, timeout_s)


@tool(CONFIG)
def cal_finish() -> dict:
    """Compute and apply the calibration (open, short and load are required; thru for S21). Does not save it."""
    return _vna.cal_finish() | {
        "note": "Kept in RAM only, lost at power-off; save_slot overwrites a slot. Verify with measure on a known load."
    }


@tool(CONFIG)
def set_correction(on: bool) -> dict:
    """Apply the calibration (on) or show raw data (off)."""
    _vna.set_correction(on)
    return {"correction_on": on}


# ---------------------------------------------------------------------------------------------- raw access
RAW_QUERIES = {"help", "info", "version", "sn", "resolution", "frequencies", "vbat"}


@tool(ACTIVE)
def raw_command(command: str, user_confirmed: bool = False, timeout_s: float = 10) -> dict:
    """Send any console command. Everything except plain queries needs user_confirmed ('reset' restarts the device).

    'scan' and 'data' are refused: they return old or half-corrected data on this firmware; use measure.
    """
    words = command.split()
    if not words:
        raise ToolError("Empty command")
    name = words[0].lower()
    if name.startswith("scan") or name == "data":
        raise ToolError(f"'{name}' returns old or half-corrected data on this firmware; use measure and get_points.")
    query = name in RAW_QUERIES or (len(words) == 1 and name in ("sweep", "marker", "cal", "recall"))
    if not query:
        confirm(user_confirmed, f"'{command}' changes the state of the device.")
    with _vna.session():
        reply = _vna.cmd(command, timeout_s)
        if not query:  # calibration or correction may have been changed behind our back
            _vna.cal_range = _vna.correction_on = None
            _vna.cal_running = False
    return {"reply": reply[:300], "lines": len(reply)}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
