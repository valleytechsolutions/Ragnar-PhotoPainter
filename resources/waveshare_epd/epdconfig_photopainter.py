# epdconfig_photopainter.py
"""
Hardware access for the 7.3" e-Paper (E) panel of the Waveshare RPi Zero
PhotoPainter.

Why this is not resources/waveshare_epd/epdconfig.py
-----------------------------------------------------
* Panel power. The PhotoPainter switches the panel's supply with BCM 27
  (Waveshare's RPi_Zero_PhotoPainter demo, epdconfig.py: ``PWR_PIN = 27``; the
  wiki notes that this differs from their generic 7.3" HAT demo). The shared
  epdconfig.py drives BCM 18, so with it the panel never powers up and BUSY
  never releases.
* Nothing is touched at import time. epdconfig.py builds its GPIO objects
  while being imported; here pins are claimed in module_init() and closed in
  module_exit(cleanup=True). Importing the driver is therefore safe anywhere
  (Ragnar imports it to validate the configured display, the tests import it
  on machines with no GPIO at all).
* A mock backend for running and testing without the board (see below).

Each backend offers the calls of Waveshare's epdconfig.py (module_init,
digital_write, digital_read, spi_writebyte2, delay_ms, module_exit; by the
Waveshare team, under the permission notice quoted in epd7in3e.py), as
methods, so epd7in3e.py keeps Waveshare's command sequence as written.

Pins (BCM numbering), from the PhotoPainter wiki and Waveshare's demo:

    RST 17   DC 25   CS 8 (CE0, driven by spidev)   BUSY 24   PWR 27
    SPI bus 0, device 0, mode 0, 4 MHz

BUSY is low while the panel controller is busy and high when it is idle.

Mock mode
---------
Set ``RAGNAR_EPD_MOCK=1`` (or ``PHOTOPAINTER_MOCK=1``) and no GPIO or SPI is
used. The mock follows the command stream: whatever the driver sends after
command 0x10 is the frame, and command 0x12 (refresh) "shows" it. Each shown
frame is decoded back to an RGB picture and kept in ``frames``; with
``PHOTOPAINTER_MOCK_DIR=/some/dir`` it is also written there as
``frame_0001.png``, ``frame_0002.png``, ... so a run without hardware can be
reviewed frame by frame. ``PHOTOPAINTER_MOCK_BUSY_MS`` (default 0) makes the
mock's refresh take that long (power on and off then take up to 0.2 s), to
exercise the busy-wait paths; 12000 is about the real panel. The mock keeps
only its last 32 frames in memory, so Ragnar can run on it for days.
"""

import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

RST_PIN = 17
DC_PIN = 25
CS_PIN = 8
BUSY_PIN = 24
PWR_PIN = 27

SPI_BUS = 0
SPI_DEVICE = 0
SPI_HZ = 4_000_000          # what Waveshare's PhotoPainter demo uses
SPI_MODE = 0b00

MOCK_ENV_VARS = ("RAGNAR_EPD_MOCK", "PHOTOPAINTER_MOCK")
MOCK_KEEP_FRAMES = 32       # frames the mock keeps in memory (out_dir gets them all)
MOCK_KEEP_COMMANDS = 4096   # command bytes the mock keeps in memory
MOCK_POWER_BUSY_MS = 200    # how long the mock's power on / power off stay busy

# Panel colour codes (4 bits per pixel) and the RGB each one stands for, used
# by the mock to turn a frame buffer back into a picture.
_CODE_RGB = {
    0x0: (0, 0, 0),          # black
    0x1: (255, 255, 255),    # white
    0x2: (255, 255, 0),      # yellow
    0x3: (255, 0, 0),        # red
    0x5: (0, 0, 255),        # blue
    0x6: (0, 255, 0),        # green
}


def mock_requested():
    """True when the environment asks for the mock backend."""
    return any(os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")
               for name in MOCK_ENV_VARS)


class PhotoPainterPi:
    """GPIO + SPI on a Raspberry Pi wired like the PhotoPainter board."""

    RST_PIN = RST_PIN
    DC_PIN = DC_PIN
    CS_PIN = CS_PIN
    BUSY_PIN = BUSY_PIN
    PWR_PIN = PWR_PIN

    is_mock = False

    def __init__(self):
        self._spi = None
        self._rst = None
        self._dc = None
        self._pwr = None
        self._busy = None
        self._lock = threading.Lock()

    # -- pins ---------------------------------------------------------------

    def _claim_pins(self):
        """Claim the GPIOs once. Raises (and holds nothing) if any is taken."""
        if self._busy is not None:
            return
        import gpiozero  # imported here so importing this module needs no GPIO

        claimed = []
        try:
            rst = gpiozero.LED(self.RST_PIN)
            claimed.append(rst)
            dc = gpiozero.LED(self.DC_PIN)
            claimed.append(dc)
            pwr = gpiozero.LED(self.PWR_PIN)
            claimed.append(pwr)
            busy = gpiozero.Button(self.BUSY_PIN, pull_up=False)
            claimed.append(busy)
        except Exception:
            for dev in claimed:
                try:
                    dev.close()
                except Exception:
                    pass
            raise
        self._rst, self._dc, self._pwr, self._busy = rst, dc, pwr, busy

    def _release_pins(self):
        for name in ("_rst", "_dc", "_pwr", "_busy"):
            dev = getattr(self, name)
            setattr(self, name, None)
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass

    def digital_write(self, pin, value):
        dev = {self.RST_PIN: self._rst, self.DC_PIN: self._dc,
               self.PWR_PIN: self._pwr}.get(pin)
        if dev is None:
            # CS is left to spidev (CE0), exactly like Waveshare's driver.
            return
        if value:
            dev.on()
        else:
            dev.off()

    def digital_read(self, pin):
        if pin == self.BUSY_PIN and self._busy is not None:
            return 1 if self._busy.value else 0
        return 0

    @staticmethod
    def delay_ms(delaytime):
        time.sleep(delaytime / 1000.0)

    # -- SPI ----------------------------------------------------------------

    def spi_writebyte(self, data):
        self._spi.writebytes(data)

    def spi_writebyte2(self, data):
        self._spi.writebytes2(data)

    # -- lifecycle ----------------------------------------------------------

    def module_init(self):
        with self._lock:
            self._claim_pins()
            self._pwr.on()
            if self._spi is None:
                import spidev
                spi = spidev.SpiDev()
                spi.open(SPI_BUS, SPI_DEVICE)
                spi.max_speed_hz = SPI_HZ
                spi.mode = SPI_MODE
                self._spi = spi
        return 0

    def module_exit(self, cleanup=False):
        """Close SPI and switch the panel's supply off (RST/DC/PWR low).

        cleanup=True also closes the GPIO devices, as Waveshare's epdconfig
        does. With gpiozero's lgpio pin factory the lines then become inputs
        (PWR is left to the board's own pull) but stay claimed by this process
        until it exits.
        """
        with self._lock:
            spi, self._spi = self._spi, None
            if spi is not None:
                try:
                    spi.close()
                except Exception:
                    pass
            for dev in (self._rst, self._dc, self._pwr):
                if dev is not None:
                    try:
                        dev.off()
                    except Exception:
                        pass
            if cleanup:
                self._release_pins()


class MockPhotoPainter:
    """Stands in for the board: follows the command stream, keeps the frames."""

    RST_PIN = RST_PIN
    DC_PIN = DC_PIN
    CS_PIN = CS_PIN
    BUSY_PIN = BUSY_PIN
    PWR_PIN = PWR_PIN

    is_mock = True
    WIDTH = 800
    HEIGHT = 480

    def __init__(self, out_dir=None, busy_ms=None):
        self.out_dir = out_dir if out_dir is not None else (os.environ.get("PHOTOPAINTER_MOCK_DIR") or None)
        if busy_ms is None:
            try:
                busy_ms = int(os.environ.get("PHOTOPAINTER_MOCK_BUSY_MS", "0") or 0)
            except ValueError:
                busy_ms = 0
        self.busy_ms = max(0, busy_ms)
        self.frames = []            # the last MOCK_KEEP_FRAMES decoded RGB images shown
        self.frames_shown = 0       # all frames shown (numbers the files in out_dir)
        self.commands = []          # the last MOCK_KEEP_COMMANDS command bytes sent
        self.powered = False
        self.spi_open = False
        self.refreshes = 0
        self._dc = 0
        self._pins = {RST_PIN: 0, DC_PIN: 0, PWR_PIN: 0}
        self._last_command = None
        self._data = bytearray()    # bytes received after the last command
        self._frame = None          # bytes received after the last 0x10
        self._busy_until = 0.0

    # -- pins ---------------------------------------------------------------

    def digital_write(self, pin, value):
        self._pins[pin] = 1 if value else 0
        if pin == DC_PIN:
            self._dc = self._pins[pin]

    def digital_read(self, pin):
        if pin == BUSY_PIN:
            return 0 if time.monotonic() < self._busy_until else 1
        return self._pins.get(pin, 0)

    @staticmethod
    def delay_ms(delaytime):
        time.sleep(delaytime / 1000.0)

    # -- SPI ----------------------------------------------------------------

    def _receive(self, data):
        if not self.spi_open:
            raise RuntimeError("mock SPI written while closed")
        if self._dc == 0:
            for byte in data:
                self._command(int(byte))
        else:
            self._data.extend(bytes(bytearray(data)))
            if self._last_command == 0x10:
                self._frame = self._data

    def spi_writebyte(self, data):
        self._receive(data)

    def spi_writebyte2(self, data):
        self._receive(data)

    def _command(self, cmd):
        self.commands.append(cmd)
        if len(self.commands) > MOCK_KEEP_COMMANDS:
            del self.commands[:-MOCK_KEEP_COMMANDS]
        self._last_command = cmd
        self._data = bytearray()
        if cmd == 0x10:
            self._frame = self._data
        elif cmd == 0x12:
            self._show()
        if self.busy_ms:
            # busy_ms is how long a refresh takes; power on/off take a moment
            busy = {0x12: self.busy_ms, 0x04: min(self.busy_ms, MOCK_POWER_BUSY_MS),
                    0x02: min(self.busy_ms, MOCK_POWER_BUSY_MS)}.get(cmd, 0)
            if busy:
                self._busy_until = time.monotonic() + busy / 1000.0

    def _show(self):
        self.refreshes += 1
        frame = self._frame
        if frame is None:
            return
        img = decode_frame(bytes(frame), self.WIDTH, self.HEIGHT)
        if img is None:
            logger.warning("mock PhotoPainter: refresh with a %d-byte frame (expected %d)",
                           len(frame), self.WIDTH * self.HEIGHT // 2)
            return
        self.frames.append(img)
        self.frames_shown += 1
        if len(self.frames) > MOCK_KEEP_FRAMES:      # bounded: Ragnar may run on the mock for days
            del self.frames[:-MOCK_KEEP_FRAMES]
        if self.out_dir:
            try:
                os.makedirs(self.out_dir, exist_ok=True)
                img.save(os.path.join(self.out_dir, f"frame_{self.frames_shown:04d}.png"))
            except Exception as exc:  # pragma: no cover - disk problems only
                logger.warning("mock PhotoPainter: could not save frame: %s", exc)

    # -- lifecycle ----------------------------------------------------------

    def module_init(self):
        self.powered = True
        self.spi_open = True
        self._pins[PWR_PIN] = 1
        return 0

    def module_exit(self, cleanup=False):
        self.spi_open = False
        self.powered = False
        for pin in (RST_PIN, DC_PIN, PWR_PIN):
            self._pins[pin] = 0


def decode_frame(buf, width=800, height=480):
    """Packed 4-bit panel buffer -> RGB PIL image (None if the size is wrong)."""
    if len(buf) != width * height // 2:
        return None
    from PIL import Image
    lut = bytes(_rgb_lut())
    try:
        import numpy as np
        packed = np.frombuffer(buf, dtype=np.uint8)
        codes = np.empty(packed.size * 2, dtype=np.uint8)
        codes[0::2] = packed >> 4
        codes[1::2] = packed & 0x0F
        rgb = np.frombuffer(lut, dtype=np.uint8).reshape(16, 3)[codes]
        return Image.fromarray(np.ascontiguousarray(rgb.reshape(height, width, 3)))
    except ImportError:
        out = bytearray()
        for byte in buf:
            hi, lo = byte >> 4, byte & 0x0F
            out += lut[hi * 3:hi * 3 + 3] + lut[lo * 3:lo * 3 + 3]
        return Image.frombytes("RGB", (width, height), bytes(out))


def _rgb_lut():
    """16 RGB triples, one per 4-bit code. Codes the panel lacks show magenta,
    so a wrong code in a frame is easy to spot."""
    lut = []
    for code in range(16):
        lut.extend(_CODE_RGB.get(code, (255, 0, 255)))
    return lut


_backend = None
_backend_lock = threading.Lock()


def get_backend():
    """The process-wide backend: the mock when asked for, the board otherwise."""
    global _backend
    with _backend_lock:
        if _backend is None:
            _backend = MockPhotoPainter() if mock_requested() else PhotoPainterPi()
        return _backend


def set_backend(backend):
    """Install a backend (tests, tools). Returns the previous one."""
    global _backend
    with _backend_lock:
        previous, _backend = _backend, backend
        return previous


def power_off_panel():
    """Switch the panel's supply off from a process that has not used it:
    claim RST, DC and PWR as outputs, low, then let them go, as Waveshare's
    module_exit does. ragnar.service runs this after Ragnar stops
    (photopainter_display.py --power-off), so the panel is not left powered
    even if Ragnar was killed in the middle of a refresh. Returns False with
    the mock, which has no supply to switch. Raises if the pins are in use."""
    backend = get_backend()
    if backend.is_mock:
        backend.module_exit(cleanup=True)
        return False
    with backend._lock:
        backend._claim_pins()        # gpiozero LEDs start low: supply off, panel in reset
    backend.module_exit(cleanup=True)
    _pull_down_pwr()
    return True


def _pull_down_pwr():
    """Releasing a pin leaves it an input with no pull, so the supply's
    enable line would float. Give PWR its power-on state instead, an input
    with the pull-down on, which holds the supply off with no process
    holding the pin. Uses Raspberry Pi OS's pinctrl (raspi-utils); without
    it the pin is left as released, as Waveshare's own code leaves it."""
    import shutil
    import subprocess
    tool = shutil.which("pinctrl")
    if not tool:
        return False
    try:
        return subprocess.run([tool, "set", str(PWR_PIN), "ip", "pd"], timeout=5,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except Exception:
        return False
