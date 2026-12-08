"""SV6301A instrument logic. docs/NOTES.md describes the firmware behaviour this is built around."""

import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

import numpy as np

F_MIN, F_MAX = 1_000_000, 6_300_000_000
P_MIN, P_MAX = 101, 1001
SLOTS = range(18)
STANDARDS = ("open", "short", "load", "thru")

CAL_NOTE = (
    "The device does not report whether correction is on nor the calibrated frequency range. Outside that range its "
    "data are wrong without any warning. If unsure, ask the user or recall_slot a suitable calibration."
)


class VnaError(Exception):
    pass


@dataclass
class Measurement:
    freq: np.ndarray
    s11: np.ndarray
    s21: np.ndarray
    sweeps: int
    time: str
    info: dict = field(default_factory=dict)


def check_sweep(start: float, stop: float, points: int) -> tuple[int, int, int]:
    """Validate here: the firmware silently clips or half-applies wrong settings."""
    start, stop = round(start), round(stop)
    if not F_MIN <= start <= stop <= F_MAX:
        raise VnaError(f"Need {F_MIN} <= start_hz <= stop_hz <= {F_MAX} (got {start}, {stop})")
    if not P_MIN <= points <= P_MAX:
        raise VnaError(f"points must be {P_MIN} to {P_MAX}")
    return start, stop, int(points)


class Vna:
    def __init__(self, link, sleep=time.sleep, clock=time.monotonic):
        self.link = link
        self.sleep, self.clock = sleep, clock
        self.last: Measurement | None = None
        self.cal_range: tuple[int, int] | None = None  # known only if set through this server
        self.correction_on: bool | None = None  # same
        self.cal_running = False
        self.model: str | None = None

    # ------------------------------------------------------------------------------------------ basics
    def cmd(self, cmd: str, timeout: float = 5.0) -> list[str]:
        return self.link.command(cmd, timeout)

    def info(self) -> dict:
        out = {}
        for ln in self.cmd("info"):
            key, sep, value = ln.partition(":")
            if sep:
                out[key.strip().lower().replace(" ", "_")] = value.strip()
        return out

    @contextmanager
    def session(self):
        """Keep the port open and make sure that the device is an SV6301A before anything else is sent."""
        with self.link.session():
            model = self.info().get("model", "unknown")
            if not model.upper().startswith("SV6301"):
                raise VnaError(f"The device on {self.link.port} is not an SV6301A (model: {model})")
            self.model = model
            yield

    def sweep(self) -> tuple[int, int, int]:
        lines = self.cmd("sweep")
        try:
            start, stop, points = (int(x) for x in lines[0].split())
        except (IndexError, ValueError) as e:
            raise VnaError(f"Unexpected reply to 'sweep': {lines}") from e
        return start, stop, points

    def set_sweep(self, start: float | None, stop: float | None, points: int | None) -> tuple[int, int, int]:
        cur = self.sweep()
        want = check_sweep(
            cur[0] if start is None else start,
            cur[1] if stop is None else stop,
            cur[2] if points is None else points,
        )
        if want != cur:
            reply = self.cmd("sweep {} {} {}".format(*want))
            got = self.sweep()
            if got != want:
                raise VnaError(f"Sweep not accepted: requested {want}, device has {got} {reply}")
        return want

    def array(self, channel: int) -> np.ndarray:
        lines = self.cmd(f"data {channel}", 10)
        try:
            vals = np.array([[float(x) for x in ln.split()] for ln in lines])
            return vals[:, 0] + 1j * vals[:, 1]
        except (ValueError, IndexError) as e:
            raise VnaError(f"Unexpected reply to 'data {channel}': {lines[:3]}") from e

    def frequencies(self) -> np.ndarray:
        return np.array([float(ln) for ln in self.cmd("frequencies", 10)])

    # ------------------------------------------------------------------------------------------ measuring
    def _wait_sweeps(self, count: int, deadline: float) -> None:
        """Wait until `count` new sweeps have been published.

        The whole buffer changes at the end of a sweep (noise makes every sweep different). Changes within 0.25 s count
        as the same sweep, because the correction is applied in place just afterwards.
        """
        base, seen, last_sweep = self.array(0), 0, float("-inf")
        while seen < count:
            if self.clock() > deadline:
                raise VnaError(
                    f"Only {seen} of {count} new sweeps within the time limit. Slow IF bandwidth or averaging on the "
                    "device? Increase timeout_s."
                )
            self.sleep(0.03)
            now = self.array(0)
            if not np.array_equal(now, base):
                base = now
                if self.clock() - last_sweep > 0.25:
                    seen, last_sweep = seen + 1, self.clock()

    def _read_stable(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Read S11, S21 and frequencies of one completely corrected sweep. The sweep must be paused."""
        self.sleep(0.2)
        for _ in range(20):
            a, b = self.array(0), self.array(1)
            self.sleep(0.15)
            if np.array_equal(a, self.array(0)) and np.array_equal(b, self.array(1)):
                return self.frequencies(), a, b
        raise VnaError("The data did not settle after pausing the sweep")

    def acquire(self, sweeps: int, timeout: float) -> Measurement:
        """Average `sweeps` fresh sweeps of the present setting.

        Two new sweeps are awaited each time: the first one may have begun before the call (other setting or DUT).
        """
        deadline = self.clock() + timeout
        want = self.sweep()
        s11 = s21 = freq = None
        for _ in range(sweeps):
            self.cmd("resume")
            self._wait_sweeps(2, deadline)
            self.sleep(0.3)  # in-place correction of the published sweep
            try:
                self.cmd("pause")
                freq, a, b = self._read_stable()
            finally:
                self.cmd("resume")
            # the device labels every point with its real frequency, rounded to its step
            same_range = len(freq) == want[2] and abs(freq[0] - want[0]) < 1e5 and abs(freq[-1] - want[1]) < 1e5
            if not (same_range and len(a) == len(b) == want[2] and self.sweep() == want):
                raise VnaError("The sweep settings changed during the measurement (touched at the device?)")
            s11 = a if s11 is None else s11 + a
            s21 = b if s21 is None else s21 + b
        return Measurement(freq, s11 / sweeps, s21 / sweeps, sweeps, time.strftime("%Y-%m-%d %H:%M:%S"))

    def measure(self, start, stop, points, sweeps: int, timeout: float) -> Measurement:
        if not 1 <= sweeps <= 100:
            raise VnaError("sweeps must be 1 to 100")
        with self.session():
            self.last = None  # a failed measurement must not leave the previous one as the current one
            self.set_sweep(start, stop, points)
            m = self.acquire(sweeps, timeout)
        m.info = {"model": self.model, "warnings": self.warnings(m.freq[0], m.freq[-1])}
        self.last = m
        return m

    def warnings(self, start: float, stop: float) -> list[str]:
        out = []
        if self.cal_running:
            out.append("A calibration is in progress: the data are uncorrected")
        if self.correction_on is False:
            out.append("Correction was switched off through this server: the data are uncorrected")
        if self.cal_range is None:
            out.append(CAL_NOTE)
        elif start < self.cal_range[0] or stop > self.cal_range[1]:
            out.append(f"Calibrated only from {self.cal_range[0]} to {self.cal_range[1]} Hz: data outside are not valid")
        return out

    def need_last(self) -> Measurement:
        if self.last is None:
            raise VnaError("No measurement yet; call measure first")
        return self.last

    # ------------------------------------------------------------------------------------------ calibration
    def cal_status(self) -> list[str]:
        return [w for w in " ".join(self.cmd("cal")).lower().split() if w in STANDARDS]

    def cal_start(self, start, stop, points) -> dict:
        with self.session():
            sweep = self.set_sweep(start, stop, points)
            if sweep[0] == sweep[1]:
                raise VnaError("The calibration range must not be zero span")
            self.cal_range, self.correction_on = None, None
            self.cmd("cal reset")
            left = self.cal_status()
            if left:
                raise VnaError(f"'cal reset' did not clear the calibration: {left}")
            self.cal_running = True
        return {"sweep": list(sweep), "missing": list(STANDARDS)}

    def cal_measure(self, standard: str, timeout: float) -> dict:
        if not self.cal_running:
            raise VnaError("Call cal_start first")
        if standard not in STANDARDS:
            raise VnaError(f"standard must be one of {', '.join(STANDARDS)}")
        with self.session():
            self.cmd("resume")
            self._wait_sweeps(2, self.clock() + timeout)  # the buffer must belong to the standard connected now
            self.sleep(0.3)
            self.cmd(f"cal {standard}", timeout)
            done = self.cal_status()
        if standard not in done:
            raise VnaError(f"The device did not accept the {standard} standard (status: {done})")
        return {"done": done, "missing": [s for s in STANDARDS if s not in done]}

    def cal_finish(self) -> dict:
        if not self.cal_running:
            raise VnaError("Call cal_start first")
        with self.session():
            done = self.cal_status()
            missing = [s for s in ("open", "short", "load") if s not in done]
            if missing:
                raise VnaError(f"Still missing: {', '.join(missing)}")
            self.cmd("cal done", 30)
            self.cmd("cal on")
            start, stop, points = self.sweep()
        self.cal_running, self.correction_on, self.cal_range = False, True, (start, stop)
        return {"calibrated_with": done, "sweep": [start, stop, points], "s21_calibrated": "thru" in done}

    def set_correction(self, on: bool) -> None:
        with self.session():
            self.cmd("cal on" if on else "cal off")
            self.correction_on = on

    # ------------------------------------------------------------------------------------------ slots
    def slots(self) -> dict[int, str]:
        out = {}
        for ln in self.cmd("recall"):
            m = re.match(r"(\d+)\s*:\s*(.*)$", ln)
            if m:
                out[int(m[1])] = re.sub(r"\s+", " ", m[2]).strip()
        if not out:
            raise VnaError("The device did not list its save/recall slots")
        return out

    def recall(self, slot: int) -> dict:
        if slot not in SLOTS:
            raise VnaError("slot must be 0 to 17")
        with self.session():
            listing = self.slots()
            self.cal_running, self.cal_range, self.correction_on = False, None, None
            reply = self.cmd(f"recall {slot}", 20)
            self.sleep(0.5)
            start, stop, points = self.sweep()
            cal = self.cal_status()
        # only trustworthy as the calibrated range if the sweep limits match the range listed for the slot
        consistent = slot_range_matches(listing.get(slot, ""), start, stop)
        if consistent and all(s in cal for s in ("open", "short", "load")):
            self.cal_range = (start, stop)
        return {
            "slot": slot,
            "listed_range": listing.get(slot),
            "sweep": [start, stop, points],
            "calibrated_with": cal,
            "matches_listing": consistent,
            "reply": reply,
        }

    def save(self, slot: int) -> dict:
        if slot not in SLOTS:
            raise VnaError("slot must be 0 to 17")
        with self.session():
            before = self.slots().get(slot)
            reply = self.cmd(f"save {slot}", 30)
            self.sleep(0.5)
            after = self.slots().get(slot)
            sweep = self.sweep()
        return {"slot": slot, "before": before, "after": after, "sweep": list(sweep), "reply": reply}


def slot_range_matches(text: str, start: float, stop: float) -> bool:
    """Compare a slot listing like '1.425 G - 1.725 G' or '1 MHz - 6.3 GHz' with a sweep range."""
    found = re.findall(r"([\d.]+)\s*([kMG])", text)
    if len(found) != 2:
        return False
    lo, hi = (float(v) * {"k": 1e3, "M": 1e6, "G": 1e9}[u] for v, u in found)
    return abs(lo - start) <= 0.002 * max(lo, 1) and abs(hi - stop) <= 0.002 * max(hi, 1)
