"""Offline tests against a simulated SV6301A (behaviour modelled on the real device, firmware 0.5.1)."""

from contextlib import contextmanager

import numpy as np
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from sv6301a_mcp import analysis as an
from sv6301a_mcp import server as srv
from sv6301a_mcp import vna as v
from sv6301a_mcp.link import LinkError, SerialLink, complete


class FakeDevice:
    """Publishes a sweep at its end; the tail of S11 stays raw for `correct_time`; scan/relabelled data stay old."""

    port = "COMX"
    sweep_time, correct_time = 1.0, 0.1

    def __init__(self):
        self.t = 0.0
        self.sent = []
        self.model = "SV6301A"
        self.cfg = (400_000_000, 6_300_000_000, 101)
        self.paused = False
        self.started, self.published, self.count = 0.0, -9.0, 0
        self.buf = self.measure(self.cfg)
        self.cal = "load open short thru"

    # time
    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.run()

    def run(self):
        while not self.paused and self.t >= self.started + self.sweep_time:
            self.started += self.sweep_time
            self.published = self.started
            self.count += 1
            self.buf = self.measure(self.cfg)

    def measure(self, cfg):
        f = np.linspace(*cfg)
        return np.round(0.5 * np.exp(-1j * f / 1e9) + 1e-5 * self.count, 6)

    # link interface
    @contextmanager
    def session(self):
        yield

    def command(self, cmd, timeout=5.0):
        self.sent.append(cmd)
        self.sleep(0.06)
        w = cmd.split()
        if cmd == "info":
            return [f"Model:        {self.model}", "Frequency:    1M ~ 6GHz"]
        if w[0] == "sweep":
            if len(w) == 1:
                return ["{} {} {}".format(*self.cfg)]
            self.cfg = (int(w[1]), int(w[2]), int(w[3]))
            self.started = self.t  # restarts; the buffer keeps the OLD data with new labels
            self.buf = np.resize(self.buf, self.cfg[2])
            return []
        if w[0] == "data":
            y = self.buf.copy()
            if w[1] == "0" and self.t < self.published + self.correct_time:
                y[len(y) // 2 :] *= 3j
            return [f"{x.real:.6f} {x.imag:.6f}" for x in y]
        if w[0] == "frequencies":
            return [str(int(x)) for x in np.linspace(*self.cfg)]
        if w[0] == "pause":
            self.paused = True
            return []
        if w[0] == "resume":
            if self.paused:
                self.started = self.t
            self.paused = False
            return []
        if w[0] == "recall":
            return ["0:   1 MHz -   6.3 GHz", "10:   1.425 G -   1.725 G"] if len(w) == 1 else []
        if w[0] == "cal":
            if len(w) == 1:
                return [self.cal] if self.cal else []
            if w[1] == "reset":
                self.cal = ""
            elif w[1] in v.STANDARDS:
                self.cal = f"{self.cal} {w[1]}".strip()
            return []
        return []


@pytest.fixture
def dev():
    return FakeDevice()


@pytest.fixture
def vna(dev):
    return v.Vna(dev, sleep=dev.sleep, clock=dev.clock)


@pytest.fixture
def server(vna, monkeypatch):
    monkeypatch.setattr(srv, "_vna", vna)
    return vna


def test_measure_returns_new_corrected_data(vna, dev):
    m = vna.measure(1e9, 2e9, 201, 1, 60)
    ideal = 0.5 * np.exp(-1j * m.freq / 1e9)
    assert np.max(np.abs(m.s11 - ideal)) < 1e-3  # neither old data nor a raw tail
    assert len(m.freq) == len(m.s11) == len(m.s21) == 201
    assert not dev.paused
    assert dev.count >= 2


@pytest.mark.parametrize("sweep_time", [0.2, 0.37, 0.5, 4.3])
@pytest.mark.parametrize("phase", [0.0, 0.11, 0.23, 0.31])
def test_measure_at_any_timing(dev, sweep_time, phase):
    dev.sweep_time, dev.t, dev.started = sweep_time, phase, 0.0
    m = v.Vna(dev, sleep=dev.sleep, clock=dev.clock).measure(1e9, 3e9, 101, 2, 120)
    assert np.max(np.abs(m.s11 - 0.5 * np.exp(-1j * m.freq / 1e9))) < 5e-3


def test_averaging_uses_different_sweeps(vna, dev):
    vna.measure(None, None, None, 3, 60)
    assert dev.count >= 6
    assert dev.sent.count("pause") == 3


def test_timeout_forgets_old_measurement_and_leaves_sweep_running(vna, dev):
    vna.measure(None, None, None, 1, 60)
    dev.sweep_time = 1000
    with pytest.raises(v.VnaError, match="new sweeps"):
        vna.measure(None, None, None, 1, 5)
    assert vna.last is None and not dev.paused


def test_wrong_device_gets_only_info(vna, dev):
    dev.model = "NanoVNA-H4"
    with pytest.raises(v.VnaError, match="not an SV6301A"):
        vna.measure(None, None, None, 1, 10)
    assert dev.sent == ["info"]


@pytest.mark.parametrize("args", [(1e5, 1e9, 101), (2e9, 1e9, 101), (1e9, 7e9, 101), (1e9, 2e9, 51), (1e9, 2e9, 2001)])
def test_invalid_sweeps_are_never_sent(vna, dev, args):
    with pytest.raises(v.VnaError):
        vna.set_sweep(*args)
    assert all(len(c.split()) == 1 for c in dev.sent)


def test_rejected_sweep_is_detected(vna, dev, monkeypatch):
    orig = dev.command
    monkeypatch.setattr(dev, "command", lambda c, t=5.0: ["error"] if c.startswith("sweep ") else orig(c, t))
    with pytest.raises(v.VnaError, match="not accepted"):
        vna.set_sweep(1e9, 2e9, 101)


def test_calibration_flow(vna, dev):
    with pytest.raises(v.VnaError):
        vna.cal_measure("open", 10)
    vna.cal_start(1e9, 2e9, 101)
    assert "progress" in vna.warnings(1e9, 2e9)[0]
    vna.cal_measure("open", 30)
    with pytest.raises(v.VnaError, match="short, load"):
        vna.cal_finish()
    vna.cal_measure("short", 30)
    out = vna.cal_measure("load", 30)
    assert out["missing"] == ["thru"]
    assert vna.cal_finish()["s21_calibrated"] is False
    assert vna.warnings(1e9, 2e9) == []
    assert "not valid" in vna.warnings(0.9e9, 2e9)[0]
    vna.set_correction(False)
    assert "uncorrected" in vna.warnings(1e9, 2e9)[0]


def test_slots(vna):
    assert vna.slots() == {0: "1 MHz - 6.3 GHz", 10: "1.425 G - 1.725 G"}
    assert v.slot_range_matches("1.425 G - 1.725 G", 1_425_000_000, 1_725_000_000)
    assert v.slot_range_matches("1 MHz - 6.3 GHz", 1_000_000, 6_300_000_000)
    assert not v.slot_range_matches("1 MHz - 6.3 GHz", 400_000_000, 6_300_000_000)
    assert not v.slot_range_matches("", 1, 2)


def test_recall_does_not_claim_unverified_range(vna):
    out = vna.recall(0)  # the fake keeps its 400 MHz sweep
    assert out["matches_listing"] is False and vna.cal_range is None


def test_unconfirmed_changes_send_nothing(server, dev):
    for call in (
        lambda: srv.recall_slot(3), lambda: srv.save_slot(0), lambda: srv.cal_start(),
        lambda: srv.raw_command("reset"), lambda: srv.raw_command("save 3"), lambda: srv.raw_command("sweep 1 2 101"),
        lambda: srv.raw_command("scan 1 2 101 7", True), lambda: srv.raw_command("DATA 0", True),
    ):
        with pytest.raises(ToolError):
            call()
    assert set(dev.sent) <= {"info", "recall"}


def test_files(server, tmp_path):
    with pytest.raises(ToolError, match="measure first"):
        srv.save_file(str(tmp_path / "a.s1p"))
    srv.measure(start_hz=1e9, stop_hz=2e9, points=101)
    for kind, columns in ((".s1p", 3), (".s2p", 9)):
        f = tmp_path / f"a{kind}"
        srv.save_file(str(f))
        rows = [ln.split() for ln in f.read_text().splitlines() if ln[0] not in "!#"]
        assert len(rows) == 101 and {len(r) for r in rows} == {columns}
        assert "# Hz S RI R 50" in f.read_text()
        with pytest.raises(ToolError):
            srv.save_file(str(f))
        srv.save_file(str(f), overwrite=True)
    srv.save_file(str(tmp_path / "a.csv"))
    with pytest.raises(ToolError):
        srv.save_file("relative.s1p")


def test_get_points(server):
    srv.measure(start_hz=1e9, stop_hz=2e9, points=101)
    assert srv.get_points([1.501e9])["data"][0]["frequency_hz"] == 1.5e9
    assert len(srv.get_points(max_points=11)["data"]) == 11
    assert len(srv.get_points(start_hz=1.2e9, stop_hz=1.3e9, max_points=1001)["data"]) == 11
    with pytest.raises(ToolError, match="Outside"):
        srv.get_points([3e9])


def test_prompt_detection():
    assert complete(b"ch> ") and complete(b"sweep\r\n1 2 3\r\nch> ")
    assert not complete(b"tech> ") and not complete(b"ch>")


def test_command_injection_is_refused():
    link = SerialLink("COM_NOT_USED")
    for bad in ("info\rreset", "", "  ", "café"):
        with pytest.raises(LinkError, match="printable"):
            link.command(bad)


# ---------------------------------------------------------------------------------------------- analysis
def test_impedance_and_vswr():
    assert an.impedance(np.array([0.0]))[0] == pytest.approx(50)
    assert an.impedance(np.array([1 / 3]))[0] == pytest.approx(100)
    assert an.vswr(np.array([1 / 3]))[0] == pytest.approx(2)


def test_bandpass_summary():
    f = np.linspace(0.9e9, 1.1e9, 1001)
    s21 = 0.9 / (1 + 2j * 50 * (f - 1e9) / 1e9)
    band = an.s21_summary(f, s21, 3.0103)["band_around_max"]
    assert band["center_hz"] == pytest.approx(1e9, rel=1e-4)
    assert band["bandwidth_hz"] == pytest.approx(20e6, rel=0.01)
    assert band["loaded_q"] == pytest.approx(50, rel=0.01)


def test_group_delay():
    f = np.linspace(1e9, 2e9, 501)
    assert np.allclose(an.group_delay(f, np.exp(-2j * np.pi * f * 5e-9)), 5e-9)
    assert an.group_delay(np.full(5, 1e9), np.ones(5)) is None


def test_dips_and_bands():
    f = np.linspace(1e9, 2e9, 1001)
    s11 = 1 - 0.95 / (1 + ((f - 1.2e9) / 5e6) ** 2) - 0.8 / (1 + ((f - 1.7e9) / 5e6) ** 2)
    out = an.s11_summary(f, s11, np.zeros_like(f), 2.0)
    assert [round(d["frequency_hz"] / 1e6) for d in out["dips"]] == [1200, 1700]
    assert len(out["bands_below_vswr_limit"]) == 2
    assert not out["bands_below_vswr_limit"][0]["cut_by_sweep_edge"]


def test_distance_to_fault():
    f = np.linspace(1e6, 3e9, 1001)
    vf = 0.66
    tau = lambda d: 2 * d / (an.C0 * vf)  # noqa: E731
    s11 = 0.1 * np.exp(-2j * np.pi * f * tau(2.0)) + 0.7 * np.exp(-2j * np.pi * f * tau(7.5))
    r = an.distance_domain(f, s11, vf, 5, -40)["reflections"]
    assert [x["distance_m"] for x in r] == pytest.approx([2.0, 7.5], abs=0.02)
    assert [x["magnitude_db"] for x in r] == pytest.approx([-20, -3.1], abs=0.3)
    with pytest.raises(ValueError):
        an.distance_domain(np.full(101, 1e9), np.ones(101), vf, 5, -40)
