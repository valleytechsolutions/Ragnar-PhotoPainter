# *****************************************************************************
# * | File        :   epd7in3e.py
# * | Function    :   Waveshare 7.3" e-Paper (E) driver for the RPi Zero
# * |                 PhotoPainter (Spectra 6: black, white, yellow, red,
# * |                 blue, green; 800x480)
# * | Author      :   Waveshare team (original epd7in3e.py, V1.0, 2022-10-20)
# * | Info        :   adapted for Ragnar on the Waveshare RPi Zero PhotoPainter
# *----------------
# The panel command sequence (init, refresh, sleep) is Waveshare's, unchanged.
# Around it this version adds what a long-running service needs:
#   * the PhotoPainter's own pin map (panel power on BCM 27), via
#     epdconfig_photopainter, which claims no GPIO until init()
#   * timeouts on every BUSY wait, so a missing or unpowered panel raises
#     instead of hanging the display thread forever
#   * a lock, so a web request and the display loop never interleave
#   * display() re-initialises a panel that was put to sleep
#   * a vectorised getbuffer(): exact colour mapping for drawn screens, and
#     dithering for pictures (Floyd-Steinberg or a clean ordered dither)
#
# Original Waveshare licence:
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documnetation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to  whom the Software is
# furished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS OR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
# *****************************************************************************

import logging
import threading
import time

from PIL import Image

from . import epdconfig_photopainter as epdconfig

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is a Ragnar requirement
    np = None

logger = logging.getLogger(__name__)

# Display resolution (native orientation is landscape)
EPD_WIDTH = 800
EPD_HEIGHT = 480
BUFFER_SIZE = EPD_WIDTH * EPD_HEIGHT // 2      # two pixels per byte

# The six inks. Draw with exactly these RGB values and the frame maps to the
# panel 1:1, with no dithering. Order = palette index used throughout.
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
YELLOW = (255, 255, 0)
RED = (255, 0, 0)
BLUE = (0, 0, 255)
GREEN = (0, 255, 0)
PALETTE = (BLACK, WHITE, YELLOW, RED, BLUE, GREEN)

# 4-bit code the panel expects for each palette entry (Waveshare's epd7in3e:
# 0000 black, 0001 white, 0010 yellow, 0011 red, 0101 blue, 0110 green; 0100
# is unused on this panel).
PANEL_CODES = (0x0, 0x1, 0x2, 0x3, 0x5, 0x6)
WHITE_BYTE = 0x11

# Roughly how each ink looks on the panel, for pictures of a frame viewed on
# a monitor (the web UI's screen.png, the docs). Pure (0, 255, 0) green or
# (255, 255, 0) yellow glare on a screen; these read like the paper does.
# Not a calibration: the panel itself is always driven with PANEL_CODES.
PREVIEW_PALETTE = (
    (30, 30, 30),        # black
    (242, 242, 236),     # white
    (238, 200, 30),      # yellow
    (196, 42, 36),       # red
    (36, 76, 168),       # blue
    (38, 128, 72),       # green
)

# How long each BUSY wait may take before the panel is declared absent.
# Waveshare measured ~12 s for a refresh; a cold panel is slower, so the
# refresh gets a wide margin.
BUSY_TIMEOUT_RESET_S = 10.0
BUSY_TIMEOUT_POWER_S = 10.0
BUSY_TIMEOUT_REFRESH_S = 60.0

DITHER_MODES = ("auto", "none", "floyd", "ordered")


class EPDBusyTimeout(TimeoutError):
    """BUSY never released: no panel, no panel power, or a wedged controller."""


# ── palette helpers (also used by photopainter_display.py) ─────────────────

def _flat_palette(colours):
    """Six RGB triples -> a 768-entry PIL palette, padded with the first
    colour (black), so any index maps to a real ink."""
    flat = []
    for rgb in colours:
        flat.extend(rgb)
    flat.extend(colours[0] * (256 - len(colours)))
    return flat


def _palette_image():
    """A 'P' image whose 256 entries are the six inks (padded with black), for
    PIL's quantize(). Padding with a real ink means any index PIL returns maps
    to a real panel colour through _INDEX_TO_CODE."""
    pal = Image.new("P", (1, 1))
    pal.putpalette(_flat_palette(PALETTE))
    return pal


def _index_to_code_table():
    table = bytearray(256)          # padded entries are black -> code 0x0
    for i, code in enumerate(PANEL_CODES):
        table[i] = code
    return bytes(table)


_PALETTE_IMAGE = _palette_image()
_INDEX_TO_CODE = _index_to_code_table()
_RGB_TO_INDEX = {rgb: i for i, rgb in enumerate(PALETTE)}

# 4x4 Bayer matrix, centred on zero (-0.47 .. +0.47)
_BAYER4 = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def _dither_enum(name):
    holder = getattr(Image, "Dither", Image)       # Pillow >= 9.1 has Image.Dither
    return getattr(holder, name)


def is_palette_exact(image):
    """True when every pixel of an RGB image is already one of the six inks."""
    colors = image.getcolors(len(PALETTE) + 1)
    if colors is None:
        return False
    return all(rgb in _RGB_TO_INDEX for _count, rgb in colors)


def to_rgb(image, background=WHITE):
    """Any PIL image -> RGB. Transparent pixels land on `background`."""
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        base = Image.new("RGB", rgba.size, background)
        base.paste(rgba, mask=rgba.split()[-1])
        return base
    return image.convert("RGB")


def quantize_indices(image, dither="auto"):
    """RGB image -> 'P' image of palette indices (0..5).

    dither:
      "auto"     exact mapping when the image only uses the six inks (drawn
                 screens), Floyd-Steinberg otherwise (pictures)
      "none"     nearest ink, no dithering
      "floyd"    Floyd-Steinberg error diffusion (PIL, fastest for photos)
      "ordered"  Bayer-ordered dithering with greys kept black/white: crisp,
                 no coloured speckle in grey areas; best for pixel art
    """
    if dither not in DITHER_MODES:
        raise ValueError(f"dither must be one of {DITHER_MODES}, not {dither!r}")
    image = to_rgb(image)
    if dither == "auto":
        if is_palette_exact(image):
            return _exact_indices(image)
        dither = "floyd"
    if dither == "ordered":
        if np is not None:
            return _index_image(ordered_dither_indices(image))
        dither = "floyd"            # pragma: no cover - numpy is required
    mode = _dither_enum("FLOYDSTEINBERG" if dither == "floyd" else "NONE")
    return image.quantize(palette=_PALETTE_IMAGE, dither=mode)


def _exact_indices(image):
    """Palette-exact RGB -> indices without any colour search."""
    if np is not None:
        a = np.asarray(image, dtype=np.uint8)
        key = (a[..., 0].astype(np.uint32) << 16) | (a[..., 1].astype(np.uint32) << 8) | a[..., 2]
        idx = np.zeros(key.shape, dtype=np.uint8)
        for i, (r, g, b) in enumerate(PALETTE):
            idx[key == ((r << 16) | (g << 8) | b)] = i
        return _index_image(idx)
    return image.quantize(palette=_PALETTE_IMAGE, dither=_dither_enum("NONE"))  # pragma: no cover


def _index_image(indices):
    """uint8 array of palette indices -> 'P' image (palette set to the inks)."""
    h, w = indices.shape
    img = Image.frombytes("P", (w, h), np.ascontiguousarray(indices, dtype=np.uint8).tobytes())
    img.putpalette(_PALETTE_IMAGE.getpalette())
    return img


def ordered_dither_indices(image, spread=110.0, grey_saturation=40.0):
    """Ordered dither to the six inks -> uint8 array of palette indices.

    Low-saturation pixels (greys, outlines, shading) are dithered between
    black and white only, by luminance; coloured pixels pick the nearest ink
    after a Bayer offset. Pixel-art sprites come out crisp, without the
    coloured noise error diffusion scatters through grey areas.
    """
    a = np.asarray(to_rgb(image), dtype=np.float32)
    h, w = a.shape[:2]
    bayer = (np.array(_BAYER4, dtype=np.float32) + 0.5) / 16.0 - 0.5
    t = np.tile(bayer, (h // 4 + 1, w // 4 + 1))[:h, :w]
    sat = a.max(axis=2) - a.min(axis=2)
    lum = a @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    bw = np.where(lum + t * 255.0 > 127.5, 1, 0).astype(np.uint8)        # white=1, black=0
    pal = np.array(PALETTE, dtype=np.float32)
    shifted = a + (t * spread)[..., None]
    dist = ((shifted[:, :, None, :] - pal[None, None, :, :]) ** 2).sum(axis=3)
    colour = dist.argmin(axis=2).astype(np.uint8)
    return np.where(sat < grey_saturation, bw, colour).astype(np.uint8)


def indices_to_rgb(index_image, palette=PALETTE):
    """Palette-index image -> RGB, by default in the exact ink colours."""
    img = index_image.copy()
    img.putpalette(_flat_palette(palette))
    return img.convert("RGB")


def preview_image(image):
    """A frame as it roughly looks on the panel, for viewing on a monitor:
    a small 'P' image in PREVIEW_PALETTE (a picture that is not drawn in the
    six inks is mapped to them first, as getbuffer() would)."""
    img = quantize_indices(image, "auto")
    img.putpalette(_flat_palette(PREVIEW_PALETTE))
    return img


def pack_indices(index_image):
    """Palette indices -> packed panel buffer (2 px per byte, first pixel in
    the high nibble), as a bytearray of BUFFER_SIZE bytes."""
    raw = index_image.tobytes()
    codes = raw.translate(_INDEX_TO_CODE)
    if np is not None:
        c = np.frombuffer(codes, dtype=np.uint8)
        return bytearray(((c[0::2] << 4) | c[1::2]).astype(np.uint8).tobytes())
    out = bytearray(len(codes) // 2)                                    # pragma: no cover
    for i in range(0, len(codes), 2):                                   # pragma: no cover
        out[i // 2] = (codes[i] << 4) | codes[i + 1]                    # pragma: no cover
    return out                                                          # pragma: no cover


class EPD:
    def __init__(self, backend=None):
        self.is_initialized = False  # Ragnar compatibility
        self.hw = backend if backend is not None else epdconfig.get_backend()
        self.reset_pin = epdconfig.RST_PIN
        self.dc_pin = epdconfig.DC_PIN
        self.busy_pin = epdconfig.BUSY_PIN
        self.cs_pin = epdconfig.CS_PIN
        self.width = EPD_WIDTH
        self.height = EPD_HEIGHT
        # Same colour constants as Waveshare's driver (24-bit BGR ints) so
        # code written against their demo keeps working.
        self.BLACK = 0x000000
        self.WHITE = 0xffffff
        self.YELLOW = 0x00ffff
        self.RED = 0x0000ff
        self.BLUE = 0xff0000
        self.GREEN = 0x00ff00
        self.dither = "auto"         # default for getbuffer()
        self.refresh_count = 0
        self.last_refresh_seconds = None
        self._asleep = True          # nothing initialised yet
        self._lock = threading.RLock()

    # -- low level ----------------------------------------------------------

    def reset(self):
        self.hw.digital_write(self.reset_pin, 1)
        self.hw.delay_ms(20)
        self.hw.digital_write(self.reset_pin, 0)         # module reset
        self.hw.delay_ms(2)
        self.hw.digital_write(self.reset_pin, 1)
        self.hw.delay_ms(20)

    def send_command(self, command):
        self.hw.digital_write(self.dc_pin, 0)
        self.hw.digital_write(self.cs_pin, 0)
        self.hw.spi_writebyte([command])
        self.hw.digital_write(self.cs_pin, 1)

    def send_data(self, data):
        self.hw.digital_write(self.dc_pin, 1)
        self.hw.digital_write(self.cs_pin, 0)
        self.hw.spi_writebyte([data])
        self.hw.digital_write(self.cs_pin, 1)

    def send_data2(self, data):
        """Send a whole buffer in one SPI transfer call."""
        self.hw.digital_write(self.dc_pin, 1)
        self.hw.digital_write(self.cs_pin, 0)
        self.hw.spi_writebyte2(data)
        self.hw.digital_write(self.cs_pin, 1)

    def ReadBusyH(self, timeout=BUSY_TIMEOUT_POWER_S, what="busy"):
        """Wait while BUSY is low (0 = busy, 1 = idle). Raises EPDBusyTimeout."""
        start = time.monotonic()
        while self.hw.digital_read(self.busy_pin) == 0:
            if time.monotonic() - start > timeout:
                raise EPDBusyTimeout(
                    f"e-Paper BUSY stayed low for {timeout:.0f}s during {what} "
                    "(panel missing, unpowered, or not a PhotoPainter?)")
            self.hw.delay_ms(10)
        return time.monotonic() - start

    def TurnOnDisplay(self):
        self.send_command(0x04)  # POWER_ON
        self.ReadBusyH(BUSY_TIMEOUT_POWER_S, "power on")

        self.send_command(0x12)  # DISPLAY_REFRESH
        self.send_data(0x00)
        took = self.ReadBusyH(BUSY_TIMEOUT_REFRESH_S, "refresh")

        self.send_command(0x02)  # POWER_OFF
        self.send_data(0x00)
        self.ReadBusyH(BUSY_TIMEOUT_POWER_S, "power off")
        return took

    # -- public API ---------------------------------------------------------

    def init(self, *_mode):
        """Power the panel and load its registers (Waveshare's sequence).

        Accepts and ignores a mode argument: Ragnar's EPDHelper passes one to
        panels that have partial-refresh modes; this panel has none."""
        with self._lock:
            try:
                if self.hw.module_init() != 0:
                    self._power_down()
                    return -1
                self.reset()
                self.ReadBusyH(BUSY_TIMEOUT_RESET_S, "reset")
                self.hw.delay_ms(30)

                self.send_command(0xAA)
                self.send_data(0x49)
                self.send_data(0x55)
                self.send_data(0x20)
                self.send_data(0x08)
                self.send_data(0x09)
                self.send_data(0x18)

                self.send_command(0x01)
                self.send_data(0x3F)

                self.send_command(0x00)
                self.send_data(0x5F)
                self.send_data(0x69)

                self.send_command(0x03)
                self.send_data(0x00)
                self.send_data(0x54)
                self.send_data(0x00)
                self.send_data(0x44)

                self.send_command(0x05)
                self.send_data(0x40)
                self.send_data(0x1F)
                self.send_data(0x1F)
                self.send_data(0x2C)

                self.send_command(0x06)
                self.send_data(0x6F)
                self.send_data(0x1F)
                self.send_data(0x17)
                self.send_data(0x49)

                self.send_command(0x08)
                self.send_data(0x6F)
                self.send_data(0x1F)
                self.send_data(0x1F)
                self.send_data(0x22)

                self.send_command(0x30)
                self.send_data(0x03)

                self.send_command(0x50)
                self.send_data(0x3F)

                self.send_command(0x60)
                self.send_data(0x02)
                self.send_data(0x00)

                self.send_command(0x61)
                self.send_data(0x03)
                self.send_data(0x20)
                self.send_data(0x01)
                self.send_data(0xE0)

                self.send_command(0x84)
                self.send_data(0x01)

                self.send_command(0xE3)
                self.send_data(0x2F)

                self.send_command(0x04)
                self.ReadBusyH(BUSY_TIMEOUT_POWER_S, "power on")
            except Exception:
                # Leave the panel unpowered rather than half-initialised.
                self._power_down()
                raise
            self.is_initialized = True
            self._asleep = False
            return 0

    def getbuffer(self, image, dither=None):
        """PIL image -> packed panel buffer.

        Takes any mode and size: 800x480 is used as is, 480x800 (portrait) is
        turned to the panel's landscape the way Waveshare's driver does
        (rotate 90), anything else is scaled to fit on white. Colours are
        mapped per `dither` (see quantize_indices; default self.dither).
        """
        img = self._fit(image)
        return pack_indices(quantize_indices(img, dither or self.dither))

    def _fit(self, image):
        img = to_rgb(image)
        size = img.size
        if size == (self.width, self.height):
            return img
        if size == (self.height, self.width):
            return img.rotate(90, expand=True)
        logger.warning("epd7in3e: image is %dx%d, expected %dx%d; scaling to fit",
                       size[0], size[1], self.width, self.height)
        scale = min(self.width / size[0], self.height / size[1])
        new = (max(1, round(size[0] * scale)), max(1, round(size[1] * scale)))
        resample = getattr(Image, "Resampling", Image).LANCZOS
        fitted = Image.new("RGB", (self.width, self.height), WHITE)
        fitted.paste(img.resize(new, resample),
                     ((self.width - new[0]) // 2, (self.height - new[1]) // 2))
        return fitted

    def display(self, image):
        """Show a buffer from getbuffer() (a PIL image is converted first).
        A full refresh: ~12 s at room temperature, longer when cold."""
        if isinstance(image, Image.Image):
            image = self.getbuffer(image)
        if len(image) != BUFFER_SIZE:
            raise ValueError(f"epd7in3e: frame buffer is {len(image)} bytes, expected {BUFFER_SIZE}")
        with self._lock:
            self._ensure_awake()
            start = time.monotonic()
            try:
                self.send_command(0x10)
                self.send_data2(image)
                self.TurnOnDisplay()
            except Exception:
                self._power_down()
                raise
            self.refresh_count += 1
            self.last_refresh_seconds = time.monotonic() - start

    def Clear(self, color=WHITE_BYTE):
        """Fill the panel with one colour: a panel code (0x0-0x6, 0x4 is not a
        colour), a byte holding one code twice (Waveshare's default 0x11 =
        white), or one of the colour constants (self.WHITE, self.RED, ...).
        Anything else raises ValueError instead of sending codes the panel
        does not have."""
        color = self._clear_byte(color)
        with self._lock:
            self._ensure_awake()
            try:
                self.send_command(0x10)
                self.send_data2(bytes([color & 0xFF]) * BUFFER_SIZE)
                self.TurnOnDisplay()
            except Exception:
                self._power_down()
                raise
            self.refresh_count += 1

    def sleep(self):
        """Power off, deep sleep, then switch the panel's supply off. init()
        (or the next display()) wakes it.

        As Waveshare's EPD_7IN3E_Sleep: POWER_OFF and a BUSY wait first, so a
        panel that was initialised but not refreshed (Ragnar's start-up check)
        has its high voltages switched off before deep sleep. After a refresh,
        which already ends with POWER_OFF, the second one is harmless
        (Waveshare's demo does the same). The supply goes off even when a step
        fails."""
        with self._lock:
            if self._asleep:
                return
            try:
                self.send_command(0x02)  # POWER_OFF
                self.send_data(0x00)
                self.ReadBusyH(BUSY_TIMEOUT_POWER_S, "power off")
                self.send_command(0x07)  # DEEP_SLEEP
                self.send_data(0XA5)
                self.hw.delay_ms(2000)
            finally:
                self._power_down()

    def module_exit(self, cleanup=False):
        with self._lock:
            self._power_down(cleanup)

    # -- helpers --------------------------------------------------------------

    def _clear_byte(self, color):
        # the colour constants first: self.RED is 0x0000FF, which as a byte
        # would be the non-existent code 0xF twice
        named = {self.BLACK: 0x0, self.WHITE: 0x1, self.YELLOW: 0x2, self.RED: 0x3,
                 self.BLUE: 0x5, self.GREEN: 0x6}
        value = int(color)
        if value in named:
            code = named[value]
        elif value <= 0x0F:
            code = value
        elif value <= 0xFF and (value >> 4) == (value & 0x0F):
            code = value & 0x0F
        else:
            code = None
        if code not in PANEL_CODES:
            raise ValueError(f"epd7in3e: no panel colour {color!r}; use a code in "
                             f"{[hex(c) for c in PANEL_CODES]} or a colour constant")
        return (code << 4) | code

    def _ensure_awake(self):
        if self._asleep or not self.is_initialized:
            if self.init() != 0:
                raise RuntimeError("epd7in3e: panel init failed")

    def _power_down(self, cleanup=False):
        try:
            self.hw.module_exit(cleanup=cleanup)
        except Exception as exc:  # pragma: no cover - hardware only
            logger.debug("epd7in3e: module_exit failed: %s", exc)
        self._asleep = True
        self.is_initialized = False

### END OF FILE ###
