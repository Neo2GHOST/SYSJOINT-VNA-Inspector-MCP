"""Serial console of the SV6301A (USB CDC, text commands, prompt 'ch> ')."""

import threading
import time
from contextlib import contextmanager

import serial
from serial.tools import list_ports

USB_ID = (0x0483, 0x5740)  # generic STM32 virtual COM port, also used by other devices
PROMPT = b"ch> "


class LinkError(Exception):
    pass


def candidate_ports() -> list[dict]:
    return [
        {"port": p.device, "description": p.description, "usb_serial": p.serial_number}
        for p in list_ports.comports()
        if (p.vid, p.pid) == USB_ID
    ]


def resolve_port(setting: str) -> str:
    if setting.strip().lower() not in ("", "auto"):
        return setting.strip()
    ports = candidate_ports()
    if len(ports) == 1:
        return ports[0]["port"]
    if not ports:
        raise LinkError(
            "No STM32 virtual COM port (0483:5740) found. Is the SV6301A connected and switched on (not asleep)?"
        )
    raise LinkError(
        f"Several STM32 virtual COM ports found ({', '.join(p['port'] for p in ports)}); set SV_PORT to the right one"
    )


def complete(buf: bytes) -> bool:
    """True if the reply ends with the prompt at the beginning of a line."""
    return buf.endswith(PROMPT) and (len(buf) == len(PROMPT) or buf[-len(PROMPT) - 1] in b"\r\n")


class SerialLink:
    """Opens the port only for the duration of a session, so other programs can use the device in between."""

    def __init__(self, port_setting: str = "auto", busy_wait: float = 3.0):
        self.port_setting = port_setting
        self.busy_wait = busy_wait
        self.lock = threading.RLock()
        self.port: str | None = None
        self._ser: serial.Serial | None = None

    def _open(self) -> None:
        self.port = resolve_port(self.port_setting)
        deadline = time.monotonic() + self.busy_wait
        while True:
            try:
                self._ser = serial.Serial(self.port, 115200, timeout=0.02, write_timeout=2)
                break
            except serial.SerialException as e:
                if time.monotonic() > deadline:
                    raise LinkError(
                        f"Cannot open {self.port}: {e}. Another program (NanoVNA-Saver, another MCP session) may be "
                        "using it."
                    ) from e
                time.sleep(0.2)
        try:
            # drop a half-typed line or the rest of an aborted output, and make sure that a console answers
            self._exchange("", 1.5)
            self._exchange("", 1.5)
        except BaseException:
            self._close()
            raise

    def _close(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            ser.close()

    @contextmanager
    def session(self):
        """Keep the port open for several commands (re-entrant)."""
        with self.lock:
            outer = self._ser is None
            if outer:
                self._open()
            try:
                yield
            finally:
                if outer:
                    self._close()

    def _exchange(self, cmd: str, timeout: float) -> str:
        try:
            self._ser.reset_input_buffer()
            self._ser.write(cmd.encode("ascii") + b"\r")
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while not complete(buf):
                if time.monotonic() > deadline:
                    raise LinkError(f"No prompt from {self.port} within {timeout:g} s after '{cmd}'")
                buf += self._ser.read(max(1, self._ser.in_waiting))
            return buf.decode("latin-1")
        except (serial.SerialException, OSError) as e:
            raise LinkError(f"Communication on {self.port} failed during '{cmd}': {e}") from e

    def command(self, cmd: str, timeout: float = 5.0) -> list[str]:
        """Send one command and return the non-empty reply lines without echo and prompt."""
        cmd = cmd.strip()
        if not cmd or any(not 32 <= ord(c) < 127 for c in cmd):
            raise LinkError("A command must be one non-empty line of printable ASCII characters")
        with self.session():
            text = self._exchange(cmd, timeout)
        lines = [ln.strip() for ln in text.replace("\r", "\n").split("\n")]
        lines = [ln for ln in lines if ln and ln != "ch>"]
        if lines and lines[0] == cmd:
            lines = lines[1:]
        if lines and lines[0] == "Command not recognised.":
            raise LinkError(f"The firmware does not know the command '{cmd}'")
        return lines
