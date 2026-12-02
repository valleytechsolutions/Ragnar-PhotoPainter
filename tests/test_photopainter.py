"""Waveshare RPi Zero PhotoPainter support.

The 7.3" e-Paper (E) driver and its mock board, the refresh policy, the two
board keys, the screens (photopainter_display.py), and the hooks into
display.py, shared.py, wipe_epd.py, ups_hat.py, the web UI and the scripts.
Everything runs without the board: the panel is the mock from
epdconfig_photopainter, the keys are fake buttons.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from datetime import datetime

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ.setdefault("RAGNAR_HEADLESS", "1")

from PIL import Image, ImageDraw  # noqa: E402

import photopainter_buttons as ppb  # noqa: E402
import photopainter_display as ppd  # noqa: E402
from resources.waveshare_epd import epd7in3e as ink  # noqa: E402
from resources.waveshare_epd import epdconfig_photopainter as board  # noqa: E402

WHITE_FRAME = (800, 480)


def _read(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


def _load_preview():
    spec = importlib.util.spec_from_file_location(
        "photopainter_preview", os.path.join(REPO, "scripts", "photopainter_preview.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def fast(monkeypatch):
    """The mock board without real-time waits (deep sleep alone takes 2 s)."""
    monkeypatch.setattr(board.MockPhotoPainter, "delay_ms", staticmethod(lambda ms: None))


@pytest.fixture
def panel(fast):
    mock = board.MockPhotoPainter(out_dir="")
    return ink.EPD(backend=mock), mock


class StuckBusy(board.MockPhotoPainter):
    """A board whose BUSY line never releases (no panel, or no panel power)."""

    fail = True

    def digital_read(self, pin):
        if pin == board.BUSY_PIN and self.fail:
            return 0
        return super().digital_read(pin)


def _white():
    return Image.new("RGB", WHITE_FRAME, ink.WHITE)


def _colours(image):
    """The set of RGB colours in an image."""
    return {c for _, c in image.convert("RGB").getcolors(1 << 24)}


# ── driver ───────────────────────────────────────────────────────────────────

def test_the_six_inks_round_trip_through_the_panel_buffer(panel):
    epd, mock = panel
    img = _white()
    draw = ImageDraw.Draw(img)
    for i, colour in enumerate(ink.PALETTE):
        draw.rectangle((i * 130, 0, i * 130 + 129, 479), fill=colour)
    img.putpixel((1, 1), ink.RED)          # odd pixel: the low nibble
    buf = epd.getbuffer(img)
    assert len(buf) == ink.BUFFER_SIZE == 800 * 480 // 2
    epd.display(buf)
    assert mock.frames[-1].tobytes() == img.tobytes()


def test_pixels_pack_with_waveshares_colour_codes():
    img = _white()
    for x, colour in enumerate((ink.BLACK, ink.WHITE, ink.YELLOW, ink.RED, ink.BLUE, ink.GREEN)):
        img.putpixel((x, 0), colour)
    buf = ink.pack_indices(ink.quantize_indices(img, "auto"))
    assert bytes(buf[:4]) == bytes([0x01, 0x23, 0x56, 0x11])
    assert set(buf[4:]) == {ink.WHITE_BYTE}


def test_a_portrait_frame_is_turned_like_waveshares_driver(panel):
    epd, _ = panel
    portrait = Image.new("RGB", (480, 800), ink.WHITE)
    portrait.putpixel((0, 0), ink.RED)
    portrait.putpixel((479, 799), ink.BLUE)
    assert epd.getbuffer(portrait) == epd.getbuffer(portrait.rotate(90, expand=True))


def test_other_sizes_are_scaled_to_fit_on_white(panel):
    epd, _ = panel
    assert set(epd.getbuffer(Image.new("RGB", (400, 240), ink.BLACK))) == {0x00}
    square = epd.getbuffer(Image.new("RGB", (100, 100), ink.BLACK))
    assert square[0] == ink.WHITE_BYTE                       # letterbox
    assert square[240 * 400 + 200] == 0x00                   # centre of the panel


def test_dither_modes_only_ever_produce_the_six_inks():
    gradient = Image.linear_gradient("L").resize((64, 48)).convert("RGB")
    rainbow = Image.merge("RGB", (gradient.convert("L"), gradient.convert("L").rotate(90),
                                  Image.new("L", (64, 48), 90)))
    for picture in (gradient, rainbow):
        for mode in ink.DITHER_MODES:
            packed = ink.pack_indices(ink.quantize_indices(picture, mode))
            nibbles = {b >> 4 for b in packed} | {b & 0x0F for b in packed}
            assert nibbles <= set(ink.PANEL_CODES), (mode, nibbles)
            shown = _colours(ink.indices_to_rgb(ink.quantize_indices(picture, mode)))
            assert shown <= set(ink.PALETTE), mode
    with pytest.raises(ValueError):
        ink.quantize_indices(gradient, "bogus")
    # drawn screens map 1:1; greys in pixel art stay black and white
    assert set(ink.quantize_indices(Image.new("RGB", (8, 8), ink.BLUE), "auto").tobytes()) == {4}
    grey = Image.new("RGB", (32, 32), (128, 128, 128))
    assert set(ink.quantize_indices(grey, "ordered").tobytes()) <= {0, 1}


def test_preview_image_shows_the_paper_colours():
    img = Image.new("RGB", (6, 1), ink.WHITE)
    for x, colour in enumerate(ink.PALETTE):
        img.putpixel((x, 0), colour)
    preview = ink.preview_image(img)
    assert preview.mode == "P"
    rgb = preview.convert("RGB")
    assert [rgb.getpixel((x, 0)) for x in range(6)] == list(ink.PREVIEW_PALETTE)


def test_clear_fills_the_panel(panel):
    epd, mock = panel
    epd.Clear()
    assert _colours(mock.frames[-1]) == {ink.WHITE}
    epd.Clear(0x3)
    assert _colours(mock.frames[-1]) == {ink.RED}


def test_command_sequence_sleep_and_wake(panel):
    epd, mock = panel
    assert epd.init() == 0
    # Waveshare's epd7in3e init, unchanged
    assert mock.commands == [0xAA, 0x01, 0x00, 0x03, 0x05, 0x06, 0x08, 0x30, 0x50, 0x60,
                             0x61, 0x84, 0xE3, 0x04]
    del mock.commands[:]
    epd.display(epd.getbuffer(_white()))
    assert mock.commands == [0x10, 0x04, 0x12, 0x02]   # data, power on, refresh, power off
    epd.sleep()
    assert mock.commands[-1] == 0x07 and not mock.powered and not mock.spi_open
    epd.sleep()                                          # already asleep: nothing sent
    assert mock.commands[-1] == 0x07 and mock.commands.count(0x07) == 1
    del mock.commands[:]
    epd.display(epd.getbuffer(_white()))                 # wakes the panel itself
    assert mock.commands[0] == 0xAA and mock.commands[-4:] == [0x10, 0x04, 0x12, 0x02]
    assert epd.refresh_count == 2 and epd.last_refresh_seconds is not None


def test_a_busy_line_that_never_releases_raises_and_powers_down(fast, monkeypatch):
    monkeypatch.setattr(ink, "BUSY_TIMEOUT_RESET_S", 0.05)
    mock = StuckBusy(out_dir="")
    epd = ink.EPD(backend=mock)
    with pytest.raises(ink.EPDBusyTimeout):
        epd.init()
    assert not mock.powered and not mock.spi_open and epd._asleep
    with pytest.raises(ink.EPDBusyTimeout):
        epd.display(epd.getbuffer(_white()))
    assert not mock.powered


def test_a_failed_module_init_leaves_the_panel_unpowered(fast):
    class NoBoard(board.MockPhotoPainter):
        def module_init(self):
            super().module_init()
            return 1

    mock = NoBoard(out_dir="")
    epd = ink.EPD(backend=mock)
    assert epd.init() == -1
    assert not mock.powered
    with pytest.raises(RuntimeError):
        epd.display(epd.getbuffer(_white()))


def test_display_rejects_a_wrong_sized_buffer(panel):
    epd, _ = panel
    with pytest.raises(ValueError):
        epd.display(bytes(100))


def test_importing_the_driver_touches_no_gpio():
    code = ("import sys; sys.path.insert(0, sys.argv[1]);"
            "from resources.waveshare_epd import epd7in3e;"
            "epd = epd7in3e.EPD();"
            "assert not epd.hw.is_mock;"
            "assert 'gpiozero' not in sys.modules and 'spidev' not in sys.modules;"
            "print('ok')")
    env = {k: v for k, v in os.environ.items()
           if k not in board.MOCK_ENV_VARS}
    out = subprocess.run([sys.executable, "-c", code, REPO], capture_output=True, text=True,
                         env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), (" Yes ", True),
                                            ("on", True), ("0", False), ("", False)])
def test_mock_is_chosen_from_the_environment(monkeypatch, value, expected):
    for name in board.MOCK_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PHOTOPAINTER_MOCK", value)
    assert board.mock_requested() is expected


def test_mock_writes_each_frame_to_a_folder(tmp_path, fast):
    mock = board.MockPhotoPainter(out_dir=str(tmp_path))
    epd = ink.EPD(backend=mock)
    epd.display(epd.getbuffer(_white()))
    assert (tmp_path / "frame_0001.png").exists()


def test_panel_command_shows_the_test_card_and_clears(fast, capsys):
    mock = board.MockPhotoPainter(out_dir="")
    previous = board.set_backend(mock)
    try:
        assert ppd.main(["--test"]) == 0
        assert ppd.main(["--clear"]) == 0
    finally:
        board.set_backend(previous)
    assert len(mock.frames) == 2 and not mock.powered
    assert _colours(mock.frames[0]) == set(ink.PALETTE)
    assert _colours(mock.frames[1]) == {ink.WHITE}
    assert "six bars" in capsys.readouterr().out
    assert ink.is_palette_exact(ppd.colour_test_card())


def test_panel_command_reports_a_missing_panel(fast, monkeypatch, capsys):
    monkeypatch.setattr(ink, "BUSY_TIMEOUT_RESET_S", 0.02)
    mock = StuckBusy(out_dir="")
    previous = board.set_backend(mock)
    try:
        assert ppd.main(["--clear"]) == 1
    finally:
        board.set_backend(previous)
    assert not mock.powered and not mock.frames
    assert "panel error" in capsys.readouterr().out


# ── refresh policy ───────────────────────────────────────────────────────────

def test_refresh_policy_decisions():
    p = ppd.RefreshPolicy(interval=300, min_gap=180, max_age=6 * 3600)
    assert p.decide(0, None, False) == (True, "first frame")
    assert p.decide(1000, 999, True, key=True) == (False, "key press")       # 1 s < 5 s
    assert p.decide(1000, 990, False, key=True) == (True, "key press")
    assert p.decide(1000, 0, True, urgent=True, quiet=True) == (False, "quiet hours")
    assert p.decide(1000, 0, True, key=True, quiet=True) == (True, "key press")
    assert p.decide(30000, 0, False) == (True, "periodic")
    assert p.decide(30000, 0, False, quiet=True) == (False, "quiet hours")
    assert p.decide(86400, 0, False, quiet=True) == (True, "periodic")       # once a day regardless
    assert p.decide(1000, 0, False) == (False, "unchanged")
    assert p.decide(200, 0, True, urgent=True) == (True, "important change")
    assert p.decide(100, 0, True, urgent=True) == (False, "waiting")
    assert p.decide(200, 0, True) == (False, "waiting")
    assert p.decide(300, 0, True) == (True, "changed")


def test_refresh_policy_floors_and_ordering():
    # Waveshare: at least 180 s between refreshes, and at least one a day
    p = ppd.RefreshPolicy(interval=10, min_gap=5, max_age=1)
    assert (p.min_gap, p.interval, p.max_age) == (180, 180, 180)
    p = ppd.RefreshPolicy(interval=100, min_gap=200, max_age=50)
    assert (p.min_gap, p.interval, p.max_age) == (200, 200, 200)
    p = ppd.RefreshPolicy(interval=10 ** 6, min_gap=10 ** 6, max_age=10 ** 7)
    assert (p.min_gap, p.interval, p.max_age) == (86400, 86400, 86400)


def test_refresh_policy_from_config_tolerates_junk():
    p = ppd.RefreshPolicy.from_config({"photopainter_refresh_interval": "120",
                                       "photopainter_min_refresh_gap": "junk",
                                       "photopainter_max_refresh_age": float("nan")})
    assert (p.min_gap, p.interval, p.max_age) == (180, 180, 21600)
    p = ppd.RefreshPolicy.from_config({})
    assert (p.min_gap, p.interval, p.max_age) == (180, 300, 21600)
    p = ppd.RefreshPolicy.from_config({"photopainter_min_refresh_gap": 30,
                                       "photopainter_max_refresh_age": 7 * 86400})
    assert (p.min_gap, p.interval, p.max_age) == (180, 300, 86400)


@pytest.mark.parametrize("text,expected", [
    ("23:00-07:00", (1380, 420)), (" 9:30 - 17:45 ", (570, 1065)), ("", None), (None, None),
    ("25:00-07:00", None), ("10:61-11:00", None), ("10:00-10:00", None), ("nonsense", None),
    ("7-9", None),
])
def test_parse_quiet_hours(text, expected):
    assert ppd.parse_quiet_hours(text) == expected


def test_quiet_hours_wrap_past_midnight():
    night = ppd.parse_quiet_hours("23:00-07:00")
    assert ppd.in_quiet_hours(night, datetime(2026, 1, 1, 23, 0))
    assert ppd.in_quiet_hours(night, datetime(2026, 1, 1, 3, 15))
    assert not ppd.in_quiet_hours(night, datetime(2026, 1, 1, 7, 0))
    assert not ppd.in_quiet_hours(night, datetime(2026, 1, 1, 12, 0))
    day = ppd.parse_quiet_hours("09:00-17:00")
    assert ppd.in_quiet_hours(day, datetime(2026, 1, 1, 9, 0))
    assert not ppd.in_quiet_hours(day, datetime(2026, 1, 1, 17, 0))
    assert not ppd.in_quiet_hours(None, datetime(2026, 1, 1, 3, 0))


def test_signatures_rank_changes():
    preview = _load_preview()
    state = preview.sample_state("dashboard")
    urgent, normal = ppd.PhotoPainterScreen.signatures(state)

    def sigs(**changes):
        return ppd.PhotoPainterScreen.signatures(dict(state, **changes))

    assert sigs(counts=dict(state["counts"], crednbr=1))[0] != urgent
    assert sigs(wifi=False)[0] != urgent
    assert sigs(page=ppd.PAGE_NETWORK)[0] != urgent
    low = sigs(battery=dict(state["battery"], level=14))
    assert low[0] != urgent
    assert sigs(battery=dict(state["battery"], level=14, charging=True))[0] == urgent
    said = sigs(says="Something else")
    assert said[0] == urgent and said[1] != normal
    assert sigs(battery=dict(state["battery"], level=81)) == (urgent, normal)   # same 10 %
    assert sigs(quality=80) == (urgent, normal)                                 # same quarter
    assert sigs(quality=74)[1] != normal


# ── keys ─────────────────────────────────────────────────────────────────────

class FakeButton:
    def __init__(self, pin, pressed=False):
        self.pin = pin
        self.is_pressed = pressed
        self.when_pressed = self.when_held = self.when_released = None
        self.closed = False

    def close(self):
        self.closed = True

    def tap(self):
        self.when_pressed()
        self.when_released()

    def hold(self):
        self.when_pressed()
        self.when_held()
        self.when_released()


def _keys(monkeypatch, stuck=(), broken=()):
    monkeypatch.setattr(ppb, "STUCK_CHECK_S", 0.05)
    made = {}

    def factory(pin):
        if pin in broken:
            raise RuntimeError("GPIO busy")
        made[pin] = FakeButton(pin, pressed=pin in stuck)
        return made[pin]

    return ppb.PhotoPainterKeys(button_factory=factory), made


def test_short_press_and_hold(monkeypatch):
    keys, made = _keys(monkeypatch)
    assert keys.start() and keys.available
    made[5].tap()
    made[6].hold()
    assert keys.pending()
    assert keys.poll_events() == ["key1", "key2_long"]     # no short press after a hold
    assert not keys.pending() and keys.poll_events() == []
    made[6].tap()
    assert keys.poll_events() == ["key2"]
    assert keys.event_seq == 3
    keys.stop()
    assert made[5].closed and made[6].closed and not keys.available


def test_a_pin_that_reads_pressed_all_the_time_is_not_a_key(monkeypatch):
    keys, made = _keys(monkeypatch, stuck=(5,))
    assert keys.start()
    assert made[5].closed and set(keys._buttons) == {"key2"}
    keys, made = _keys(monkeypatch, stuck=(5, 6))
    assert not keys.start() and not keys.available


def test_a_key_that_cannot_be_claimed_leaves_the_other(monkeypatch):
    keys, made = _keys(monkeypatch, broken=(5,))
    assert keys.start() and set(keys._buttons) == {"key2"}


def test_key_pins_from_config():
    assert ppb.PhotoPainterKeys.from_config({}).pins == {"key1": 5, "key2": 6}
    keys = ppb.PhotoPainterKeys.from_config({"photopainter_key1_gpio": -1,
                                             "photopainter_key2_gpio": "13",
                                             "photopainter_keys_pull_up": False})
    assert keys.pins == {"key1": None, "key2": 13} and keys.pull_up is False
    assert ppb.PhotoPainterKeys.from_config({"photopainter_key1_gpio": "x"}).pins["key1"] == 5


# ── the screen ───────────────────────────────────────────────────────────────

def _shared(tmp_path, **attrs):
    sd = types.SimpleNamespace(config={}, fontdir=None, staticpicdir=None, webdir=str(tmp_path),
                               ragnarorch_status="IDLE", ragnarsays="Hello there",
                               ragnarstatustext2="WiFi: HomeNet", wifi_connected=True,
                               wifi_signal_quality=80, screen_reversed=0,
                               display_should_exit=False, imagegen=None)
    for key in ppd.COUNT_KEYS:
        setattr(sd, key, 0)
    sd.__dict__.update(attrs)
    return sd


@pytest.fixture
def screen(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(ppd, "primary_ip", lambda: "192.168.1.42")
    mock = board.MockPhotoPainter(out_dir="")
    sd = _shared(tmp_path)
    return ppd.PhotoPainterScreen(shared_data=sd, epd=ink.EPD(backend=mock)), sd, mock


def test_first_tick_shows_the_frame_and_puts_the_panel_to_sleep(screen, tmp_path):
    s, sd, mock = screen
    assert s.tick(now=1000.0)
    assert s.last_reason == "first frame" and len(mock.frames) == 1
    assert not mock.powered and not mock.spi_open            # deep sleep, supply off
    preview = Image.open(tmp_path / "screen.png")
    assert preview.mode == "P" and preview.size == WHITE_FRAME
    assert _colours(preview) <= set(ink.PREVIEW_PALETTE)
    assert not (tmp_path / "screen.png.tmp").exists()


def test_the_panel_shows_exactly_what_was_drawn(screen):
    s, sd, mock = screen
    for rotation in (0, 90, 180, 270):
        sd.screen_reversed = rotation
        image = s.refresh(s.cheap_state(), "test")
        assert image.size == ((480, 800) if rotation in (90, 270) else WHITE_FRAME)
        assert ink.is_palette_exact(image)
        assert mock.frames[-1].tobytes() == s.to_native(image, rotation).tobytes()


def test_ordinary_changes_wait_for_the_interval_important_ones_for_the_gap(screen):
    s, sd, mock = screen
    t0 = 1000.0
    assert s.tick(now=t0)
    assert not s.tick(now=t0 + 1)                    # between state polls
    assert not s.tick(now=t0 + 400)                  # nothing changed
    sd.ragnarsays = "Something new"
    t1 = t0 + 400
    s._last_refresh = t1                             # pretend the last refresh ended at t1
    assert not s.tick(now=t1 + 100)
    assert s.tick(now=t1 + 301) and s.last_reason == "changed"
    t2 = s._last_refresh
    sd.crednbr = 1
    assert not s.tick(now=t2 + 100)
    assert s.tick(now=t2 + 181) and s.last_reason == "important change"
    assert len(mock.frames) == 3


def test_quiet_hours_hold_automatic_refreshes_but_not_keys(screen, monkeypatch):
    s, sd, mock = screen
    monkeypatch.setattr(ppd, "in_quiet_hours", lambda window, when: True)
    assert s.tick(now=1000.0)                        # the first frame still goes out
    sd.crednbr = 3
    assert not s.tick(now=50000.0)
    s.handle_key("key1")
    assert s.tick(now=50001.0) and s.last_reason == "key press"


def test_keys_change_pages(screen):
    s, sd, mock = screen
    assert s.tick(now=1000.0)
    s.handle_key("key2")
    assert s.page == ppd.PAGE_NETWORK
    assert not s.tick(now=1002.0)                     # within 5 s of the last refresh
    assert s.tick(now=1006.0) and s.last_reason == "key press"
    s.handle_key("key2")
    assert s.page == ppd.PAGE_SYSTEM
    s.handle_key("key2")
    assert s.page == ppd.PAGE_DASHBOARD               # wraps round
    s.handle_key("key2")
    s.handle_key("key2_long")
    assert s.page == ppd.PAGE_DASHBOARD
    s._key_request = False
    s.handle_key("bogus")
    assert not s._key_request
    s.handle_key("key1_long")                         # holding KEY1 still refreshes
    assert s._key_request and s.page == ppd.PAGE_DASHBOARD


def test_network_diagnostics_keep_their_one_screen(screen):
    s, sd, mock = screen
    sd.config["network_diagnostic_mode"] = True
    s.handle_key("key2")
    assert s.page == ppd.PAGE_DASHBOARD and s._key_request


def test_every_page_renders_from_live_state(screen):
    s, sd, mock = screen
    for page in ppd.PAGES:
        s.page = page
        image = s.refresh(s.cheap_state(), "test")
        assert ink.is_palette_exact(image)


def test_panel_failure_backs_off_and_keeps_the_preview_fresh(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(ppd, "primary_ip", lambda: None)
    monkeypatch.setattr(ink, "BUSY_TIMEOUT_RESET_S", 0.02)
    mock = StuckBusy(out_dir="")
    sd = _shared(tmp_path)
    s = ppd.PhotoPainterScreen(shared_data=sd, epd=ink.EPD(backend=mock))
    preview = tmp_path / "screen.png"
    t0 = 1000.0
    assert s.tick(now=t0)                                    # the panel fails...
    assert s.panel_error and s._panel_failures == 1 and not mock.powered
    assert preview.exists()                                  # ...the preview does not
    retry_at = s._panel_retry_at
    assert retry_at >= t0 + ppd.PANEL_RETRY_S[0]

    # an ordinary refresh during the back-off updates the preview only
    preview.unlink()
    sd.ragnarsays = "Still here"
    s._last_refresh = t0 - 1000
    commands = len(mock.commands)
    assert s.tick(now=t0 + 10)
    assert preview.exists() and len(mock.commands) == commands and s._panel_stale
    assert s._panel_retry_at == retry_at                     # the retry is not pushed out

    # when the back-off ends the panel gets the current frame
    mock.fail = False
    assert not s.tick(now=retry_at - 1)
    assert s.tick(now=retry_at + ppd.STATE_POLL_S)           # at the next state poll
    assert s.last_reason == "panel retry" and s.panel_error is None
    assert s._panel_failures == 0 and not s._panel_stale and len(mock.frames) == 1


def test_a_key_press_retries_a_failed_panel_at_once(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(ppd, "primary_ip", lambda: None)
    monkeypatch.setattr(ink, "BUSY_TIMEOUT_RESET_S", 0.02)
    mock = StuckBusy(out_dir="")
    s = ppd.PhotoPainterScreen(shared_data=_shared(tmp_path), epd=ink.EPD(backend=mock))
    assert s.tick(now=1000.0) and s._panel_failures == 1
    mock.fail = False
    s.handle_key("key1")
    assert s.tick(now=1010.0) and s.last_reason == "key press"
    assert s.panel_error is None and len(mock.frames) == 1


def test_the_footer_reports_a_panel_error(screen):
    s, sd, mock = screen
    s.panel_error = "e-Paper BUSY stayed low"
    state = s.collect_state()
    assert state["panel"]["error"] == "e-Paper BUSY stayed low"
    assert ink.is_palette_exact(s.render(state))


class FakeDisplay:
    """The parts of display.Display the PhotoPainter loop uses."""

    def __init__(self, sd, helper=None):
        self.shared_data = sd
        self.epd_helper = helper
        self.comments = []

    def display_comment(self, status):
        self.comments.append(status)
        self.shared_data.ragnarsays = f"said for {status}"
        self.shared_data.ragnarstatustext = status

    def _wardriving_active_cheap(self):
        return False

    def _unit_display_title(self):
        return "RAGNAR"


def test_tick_keeps_ragnars_remarks_and_frames_going(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(ppd, "primary_ip", lambda: None)
    sd = _shared(tmp_path, ragnarorch_status="NetworkScanner")
    disp = FakeDisplay(sd)
    s = ppd.PhotoPainterScreen(display=disp, epd=ink.EPD(backend=board.MockPhotoPainter(out_dir="")))
    assert s.tick(now=1000.0)
    assert disp.comments == ["NetworkScanner"]
    assert sd.ragnarstatustext == "NetworkScanner"
    assert s.cheap_state()["says"] == "said for NetworkScanner"


def test_a_frame_is_picked_when_none_was_yet(screen):
    s, sd, mock = screen
    frame = Image.open(os.path.join(REPO, "resources", "images", "status", "IDLE", "IDLE1.bmp"))
    sd.update_image_randomizer = lambda: setattr(sd, "imagegen", frame)
    assert s.collect_state()["frame"] is frame


class NullHelper:
    """display.py's _NullEPDHelper: every attribute is a do-nothing lambda."""

    def __getattr__(self, _name):
        return lambda *args, **kwargs: None


def test_the_panel_comes_from_displays_helper(tmp_path, fast):
    sd = _shared(tmp_path)
    epd = ink.EPD(backend=board.MockPhotoPainter(out_dir=""))
    helper = types.SimpleNamespace(epd=epd)
    assert ppd.PhotoPainterScreen(display=FakeDisplay(sd, helper)).epd is epd


def test_no_panel_in_headless_mode(tmp_path):
    sd = _shared(tmp_path, _headless_mode=True)
    assert ppd.PhotoPainterScreen(display=FakeDisplay(sd, NullHelper())).epd is None


def test_a_panel_that_failed_at_start_is_tried_again(tmp_path, fast):
    previous = board.set_backend(board.MockPhotoPainter(out_dir=""))
    try:
        sd = _shared(tmp_path)
        s = ppd.PhotoPainterScreen(display=FakeDisplay(sd, NullHelper()))
        assert isinstance(s.epd, ink.EPD) and s.epd.hw.is_mock
    finally:
        board.set_backend(previous)


def test_run_sleeps_the_panel_and_stops_cleanly(screen, monkeypatch):
    s, sd, mock = screen
    monkeypatch.setattr(ppd, "WARMUP_TIMEOUT_S", 0)
    s.epd.init()                                    # shared.py leaves the panel powered
    assert mock.powered
    sd.config["photopainter_keys_enabled"] = False
    calls = []

    def tick(now=None):
        calls.append(now)
        sd.display_should_exit = True
        return False

    monkeypatch.setattr(s, "tick", tick)
    s.run()
    assert not mock.powered and mock.commands[-1] == 0x07 and calls == [None]


def test_key_settings_apply_without_a_restart(screen, monkeypatch):
    s, sd, mock = screen
    made = []

    class FakeKeys:
        pins = {}

        def __init__(self, cfg):
            self.cfg = dict(cfg)
            self.stopped = False

        @classmethod
        def from_config(cls, cfg):
            made.append(cls(cfg))
            return made[-1]

        def start(self):
            return True

        def stop(self):
            self.stopped = True

        def poll_events(self):
            return []

        def pending(self):
            return False

    monkeypatch.setattr(ppb, "PhotoPainterKeys", FakeKeys)
    s._start_keys()
    assert len(made) == 1 and s.keys is made[0]
    s.tick(now=1000.0)
    assert len(made) == 1                            # nothing changed
    sd.config["photopainter_key1_gpio"] = 13
    s.tick(now=1010.0)
    assert len(made) == 2 and made[0].stopped and made[1].cfg["photopainter_key1_gpio"] == 13
    sd.config["photopainter_keys_enabled"] = False
    s.tick(now=1020.0)
    assert s.keys is None and made[1].stopped and len(made) == 2


def test_every_screen_renders_in_six_inks_without_losing_rows(tmp_path, fast):
    preview = _load_preview()
    written = preview.render_previews(str(tmp_path), rotations=(0, 90, 180, 270))
    assert len(written) == len(preview.SCENARIOS) * 4
    assert (tmp_path / "contact_sheet.png").exists()


def test_the_shieldmaiden_renders_in_colour(tmp_path, fast):
    if not os.path.isdir(os.path.join(REPO, "resources", "images", "status", "woman", "color")):
        pytest.skip("no colour frames for the female character")
    preview = _load_preview()
    written = preview.render_previews(str(tmp_path), rotations=(0,), woman=True,
                                      scenarios=("dashboard", "dashboard-attack"))
    assert len(written) == 2


# ── hooks into Ragnar ────────────────────────────────────────────────────────

def test_shared_knows_the_photopainter():
    import shared
    assert shared.DISPLAY_PROFILES["epd7in3e"] == {"ref_width": 800, "ref_height": 480,
                                                   "default_flip": False}
    assert "epd7in3e" in shared.BUILT_IN_PANELS
    assert shared.resolve_epd_type("7in3_photopainter", "epd2in13_V4") == "epd7in3e"
    assert shared.resolve_epd_type("epd7in3e") == "epd7in3e"
    defaults = shared.SharedData.__new__(shared.SharedData).get_default_config()
    assert (defaults["epd_type"], defaults["ref_width"], defaults["ref_height"]) == ("epd7in3e", 800, 480)
    assert defaults["photopainter_quiet_hours"] == ""
    policy = ppd.RefreshPolicy.from_config(defaults)
    assert (policy.interval, policy.min_gap, policy.max_age) == (300, 180, 21600)
    assert ppb.PhotoPainterKeys.from_config(defaults).pins == {"key1": 5, "key2": 6}
    assert defaults["photopainter_keys_enabled"] is True


def _import_display():
    try:
        import display
    except Exception as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"display.py unimportable here: {exc}")
    return display


def test_display_hands_the_photopainter_to_its_own_loop(monkeypatch):
    display = _import_display()
    calls = []
    monkeypatch.setattr(ppd, "run_on", calls.append)
    fake = types.SimpleNamespace(config={"epd_type": "epd7in3e"})
    display.Display.run(fake)
    assert calls == [fake]


def test_display_setup_leaves_the_panel_and_keys_alone(monkeypatch):
    display = _import_display()

    class Helper:
        def __init__(self):
            self.calls = []

        def init_partial_update(self):
            self.calls.append("partial")

    def fail(*args, **kwargs):
        raise AssertionError("the 2.7\" HAT key listener must not start on the PhotoPainter")

    monkeypatch.setattr(display, "EPDButtonListener", fail)
    helper = Helper()
    sd = types.SimpleNamespace(config={"epd_type": "epd7in3e", "wifi_default_interface": "auto"},
                               epd_helper=helper, screen_reversed=0, web_screen_reversed=0,
                               display_should_exit=True, scale_factor_x=1.5, scale_factor_y=1.0)
    d = display.Display(sd)
    assert helper.calls == [] and d.button_listener is None


def test_wipe_skips_the_photopainter(monkeypatch, capsys):
    import wipe_epd
    monkeypatch.setattr(wipe_epd, "resolve_epd_type", lambda: "epd7in3e")
    monkeypatch.setattr(wipe_epd, "wipe_display", lambda epd_type: pytest.fail("wiped"))
    assert wipe_epd.main() == 0
    assert "epd7in3e" in capsys.readouterr().out


class FakeIna:
    def read_word(self, register):
        import ups_hat
        return {ups_hat.REG_BUS_VOLTAGE: int(round(3.9 / 0.004)) << 3,
                ups_hat.REG_SHUNT_VOLTAGE: 0}[register]

    def close(self):
        pass


def _opener(bus, address):
    if address != 0x43:
        raise OSError(121, "Remote I/O error")
    return FakeIna()


def test_the_battery_is_named_after_the_photopainter():
    import ups_hat
    m = ups_hat.UpsHatMonitor(types.SimpleNamespace(config={"epd_type": "epd7in3e"}), opener=_opener)
    assert m.probe() and m.poll()
    assert m.get_model() == "Waveshare PhotoPainter battery"
    assert m.get_battery_level() == pytest.approx(75.0)
    other = ups_hat.UpsHatMonitor(types.SimpleNamespace(config={"epd_type": "epd2in13_V4"}),
                                  opener=_opener)
    assert other.probe() and other.get_model() == "Waveshare UPS HAT (C)"


def test_web_ui_and_portal_offer_the_photopainter():
    js = _read("web/scripts/ragnar_modern.js")
    assert "if (epd_type === 'epd7in3e') return '7in3_photopainter';" in js
    assert "{ value: '7in3_photopainter'," in js
    for key in ("photopainter_refresh_interval", "photopainter_min_refresh_gap",
                "photopainter_max_refresh_age", "photopainter_quiet_hours",
                "photopainter_keys_enabled", "photopainter_key1_gpio", "photopainter_key2_gpio"):
        assert f"'{key}'" in js and f"    {key}: {{" in js       # in a section, with a label
    assert '<option value="epd7in3e">' in _read("web/captive_portal.html")


def test_web_app_accepts_the_photopainter():
    try:
        import webapp_modern as webapp
    except Exception as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"webapp_modern unimportable here: {exc}")
    assert "epd7in3e" in webapp._VALID_DISPLAY_DRIVERS
    assert {"photopainter_key1_gpio", "photopainter_key2_gpio"} <= webapp.CONFIG_HARDWARE_KEYS


@pytest.mark.parametrize("script", ["install_ragnar.sh", "installhead.sh",
                                    "scripts/set_display_mode.sh", "update_ragnar.sh"])
def test_scripts_parse(script):
    out = subprocess.run(["bash", "-n", os.path.join(REPO, script)], capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("epd_type,wipes", [("epd7in3e", False), ("epd2in13_V4", True)])
def test_display_mode_unit_wipes_only_panels_that_need_it(tmp_path, epd_type, wipes):
    unit = tmp_path / "ragnar.service"
    unit.write_text("")
    install = tmp_path / "Ragnar"
    install.mkdir()
    env = dict(os.environ, RAGNAR_PATH=str(install), RAGNAR_UNIT=str(unit),
               PATH=os.path.dirname(sys.executable) + ":/usr/bin:/bin")   # no systemctl
    out = subprocess.run(["bash", os.path.join(REPO, "scripts", "set_display_mode.sh"), "display",
                          epd_type, "--no-restart"], capture_output=True, text=True, env=env,
                         timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    text = unit.read_text()
    assert f"ExecStart=/usr/bin/python3 -OO {install}/Ragnar.py" in text
    assert ("wipe_epd.py" in text) is wipes
    assert json.loads((install / "config" / "shared_config.json").read_text())["epd_type"] == epd_type


def test_installer_offers_the_photopainter():
    sh = _read("install_ragnar.sh")
    assert 'RAGNAR_REPO_URL="https://github.com/valleytechsolutions/Ragnar-PhotoPainter.git"' in sh
    assert "https://github.com/PierreGode/Ragnar.git" not in sh       # installs this fork
    assert 'EPD_VERSION="epd7in3e"' in sh and "photopainter)" in sh
    assert "for drv in gc9a01 st7735s st7789v2 ili9486 whisplay ssd1306 lcd1602 max7219 epd7in3e" in sh


def test_updater_repairs_to_this_fork():
    import git_updater
    assert git_updater.DEFAULT_REMOTE_URL.endswith("/valleytechsolutions/Ragnar-PhotoPainter.git")
    assert "valleytechsolutions/Ragnar-PhotoPainter.git" in _read("update_ragnar.sh")


def test_provenance_still_names_the_official_repository():
    """The fork must keep Ragnar's attribution and report itself honestly."""
    import provenance
    assert provenance.CANONICAL_REPO == "https://github.com/PierreGode/Ragnar.git"
    assert "Pierre Gode" in provenance.author()
