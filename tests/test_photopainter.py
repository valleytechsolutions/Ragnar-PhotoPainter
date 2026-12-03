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
import time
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
    epd.Clear(0x55)                                  # a byte holding one code twice
    assert _colours(mock.frames[-1]) == {ink.BLUE}
    # Waveshare's colour constants (24-bit BGR): RED is 0x0000FF, not code 0xF twice
    for constant, colour in ((epd.RED, ink.RED), (epd.GREEN, ink.GREEN), (epd.YELLOW, ink.YELLOW),
                             (epd.BLACK, ink.BLACK), (epd.WHITE, ink.WHITE)):
        epd.Clear(constant)
        assert _colours(mock.frames[-1]) == {colour}
    shown = len(mock.frames)
    for bogus in (0x4, 0x44, 0xF, 0x12, 0x123456):       # codes the panel does not have
        with pytest.raises(ValueError):
            epd.Clear(bogus)
    assert len(mock.frames) == shown


def test_command_sequence_sleep_and_wake(panel):
    epd, mock = panel
    assert epd.init() == 0
    # Waveshare's epd7in3e init, unchanged
    assert mock.commands == [0xAA, 0x01, 0x00, 0x03, 0x05, 0x06, 0x08, 0x30, 0x50, 0x60,
                             0x61, 0x84, 0xE3, 0x04]
    del mock.commands[:]
    epd.display(epd.getbuffer(_white()))
    assert mock.commands == [0x10, 0x04, 0x12, 0x02]   # data, power on, refresh, power off
    epd.sleep()                                          # Waveshare's Sleep: power off, deep sleep
    assert mock.commands[-2:] == [0x02, 0x07] and not mock.powered and not mock.spi_open
    epd.sleep()                                          # already asleep: nothing sent
    assert mock.commands[-1] == 0x07 and mock.commands.count(0x07) == 1
    del mock.commands[:]
    epd.display(epd.getbuffer(_white()))                 # wakes the panel itself
    assert mock.commands[0] == 0xAA and mock.commands[-4:] == [0x10, 0x04, 0x12, 0x02]
    assert epd.refresh_count == 2 and epd.last_refresh_seconds is not None


def test_a_panel_that_was_only_initialised_is_powered_off_before_deep_sleep(panel):
    """Ragnar's start-up check initialises the panel (ending in POWER_ON) and
    refreshes nothing; sleep() must switch the high voltages off first."""
    epd, mock = panel
    assert epd.init() == 0 and mock.commands[-1] == 0x04
    epd.sleep()
    assert mock.commands[-2:] == [0x02, 0x07] and not mock.powered


def test_the_mock_keeps_a_bounded_history(fast, monkeypatch):
    monkeypatch.setattr(board, "MOCK_KEEP_FRAMES", 3)
    mock = board.MockPhotoPainter(out_dir="")
    epd = ink.EPD(backend=mock)
    for _ in range(5):
        epd.display(epd.getbuffer(_white()))
    assert len(mock.frames) == 3 and mock.frames_shown == 5 and mock.refreshes == 5
    assert len(mock.commands) <= board.MOCK_KEEP_COMMANDS


def test_the_mocks_refresh_takes_its_time_but_power_switching_does_not(monkeypatch):
    monkeypatch.setattr(board.MockPhotoPainter, "delay_ms", staticmethod(lambda ms: None))
    mock = board.MockPhotoPainter(out_dir="", busy_ms=600)
    epd = ink.EPD(backend=mock)
    epd.init()
    epd.display(epd.getbuffer(_white()))
    assert epd.last_refresh_seconds >= 0.6
    assert epd.last_refresh_seconds < 0.6 + 2 * board.MOCK_POWER_BUSY_MS / 1000 + 0.3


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


@pytest.fixture
def cli_state(tmp_path, monkeypatch):
    """The command line's record of the last refresh, in a temporary folder."""
    path = tmp_path / "data" / ppd.STATE_FILE
    monkeypatch.setattr(ppd, "default_state_path", lambda: str(path))
    return path


def test_panel_command_shows_the_test_card_and_clears(fast, cli_state, monkeypatch, capsys):
    waits = []
    monkeypatch.setattr(ppd.time, "sleep", waits.append)
    mock = board.MockPhotoPainter(out_dir="")
    previous = board.set_backend(mock)
    try:
        assert ppd.main(["--test"]) == 0
        assert ppd.read_last_refresh(str(cli_state)) is not None   # Ragnar's next start knows
        assert not waits
        assert ppd.main(["--clear"]) == 0                          # right after: waits first
    finally:
        board.set_backend(previous)
    assert len(waits) == 1 and ppd.MIN_GAP_FLOOR - 5 < waits[0] <= ppd.MIN_GAP_FLOOR
    assert len(mock.frames) == 2 and not mock.powered
    assert _colours(mock.frames[0]) == set(ink.PALETTE)
    assert _colours(mock.frames[1]) == {ink.WHITE}
    out = capsys.readouterr().out
    assert "six bars" in out and "at least 180 s between refreshes" in out
    assert ink.is_palette_exact(ppd.colour_test_card())


def test_panel_command_reports_a_missing_panel(fast, cli_state, monkeypatch, capsys):
    monkeypatch.setattr(ink, "BUSY_TIMEOUT_RESET_S", 0.02)
    mock = StuckBusy(out_dir="")
    previous = board.set_backend(mock)
    try:
        assert ppd.main(["--clear"]) == 1
    finally:
        board.set_backend(previous)
    assert not mock.powered and not mock.frames
    out = capsys.readouterr().out
    assert "panel error" in out and "The panel did not answer" in out
    assert not cli_state.exists()                    # nothing was refreshed


@pytest.mark.parametrize("exc,hint", [
    (FileNotFoundError(2, "No such file or directory"), "SPI is off"),
    (RuntimeError("GPIO busy"), "sudo systemctl stop ragnar"),
    (ModuleNotFoundError("No module named 'spidev'", name="spidev"), "spidev is missing"),
    (PermissionError(13, "Permission denied"), "sudo"),
    (ink.EPDBusyTimeout("e-Paper BUSY stayed low"), "did not answer"),
    (ValueError("something else"), None),
])
def test_panel_errors_come_with_what_to_do(exc, hint):
    got = ppd.panel_error_hint(exc)
    assert (got is None) if hint is None else (hint in got)


class FakePin:
    def __init__(self):
        self.level = 0
        self.closed = False

    def on(self):
        self.level = 1

    def off(self):
        self.level = 0

    def close(self):
        self.closed = True


def test_power_off_switches_the_panel_supply_off(capsys):
    pins = {}

    class FakePi(board.PhotoPainterPi):
        def _claim_pins(self):
            for name in ("_rst", "_dc", "_pwr", "_busy"):
                pins[name] = FakePin()
                pins[name].level = 1                   # whatever a killed Ragnar left
                setattr(self, name, pins[name])

    previous = board.set_backend(FakePi())
    try:
        assert ppd.main(["--power-off"]) == 0
    finally:
        board.set_backend(previous)
    assert all(pins[n].level == 0 for n in ("_rst", "_dc", "_pwr"))
    assert all(pin.closed for pin in pins.values())
    assert "supply is off" in capsys.readouterr().out


def test_power_off_with_the_mock_or_busy_pins(capsys):
    mock = board.MockPhotoPainter(out_dir="")
    mock.module_init()
    previous = board.set_backend(mock)
    try:
        assert ppd.main(["--power-off"]) == 0 and not mock.powered
    finally:
        board.set_backend(previous)
    assert "Mock panel" in capsys.readouterr().out

    class BusyPi(board.PhotoPainterPi):
        def _claim_pins(self):
            raise RuntimeError("GPIO busy")

    previous = board.set_backend(BusyPi())
    try:
        assert ppd.main(["--power-off"]) == 1
    finally:
        board.set_backend(previous)
    assert "sudo systemctl stop ragnar" in capsys.readouterr().out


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
    # at most KEY_BURST key refreshes in any 180 s
    assert p.decide(1000, 990, False, key=True, key_burst=ppd.KEY_BURST - 1) == (True, "key press")
    assert p.decide(1000, 990, False, key=True, key_burst=ppd.KEY_BURST) == \
        (False, "too many key presses")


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
    ("23-7", (1380, 420)), ("7-9", (420, 540)), ("23.00-07.30", (1380, 450)),
    ("23h00-7h", (1380, 420)), ("23H-7H", (1380, 420)), ("22:00–06:30", (1320, 390)),
    ("22:00 — 06:30", (1320, 390)), ("23:00 to 07:00", (1380, 420)),
    ("18:00-24:00", (1080, 1440)), ("00:00-24:00", (0, 1440)), ("24:00-07:00", None),
    ("18:00-24:30", None), ("11pm-7am", None), ("23:00-", None), ("2300-0700", None),
    ("23:0-07:00", None),
])
def test_parse_quiet_hours(text, expected):
    assert ppd.parse_quiet_hours(text) == expected


def test_quiet_hours_print_on_the_24_hour_clock():
    assert ppd.format_quiet_hours((1380, 420)) == "23:00-07:00"
    assert ppd.format_quiet_hours((1080, 1440)) == "18:00-24:00"
    assert ppd.in_quiet_hours((1080, 1440), datetime(2026, 1, 1, 23, 59))
    assert not ppd.in_quiet_hours((1080, 1440), datetime(2026, 1, 1, 0, 0))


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
    assert sigs(quality=80) == (urgent, normal)          # the bars drawn count, not the reading
    assert sigs(wifi_level=3)[1] != normal
    assert sigs(ip="192.168.1.99")[1] != normal          # the address is in every footer


def test_signal_bars_hold_at_a_step():
    """A reading hovering at a step keeps the bars on the panel; it takes a
    move of WIFI_HOLD past the step to change them."""
    bars = ppd.wifi_bars
    assert [bars(q) for q in (None, 0, 8, 28, 52, 70, 100)] == [4, 0, 1, 2, 3, 4, 4]
    assert bars(51, shown=3) == 3 and bars(53, shown=2) == 2      # within the hold
    assert bars(48, shown=3) == 2 and bars(56, shown=2) == 3      # well past the step
    assert bars(20, shown=4) == 1                                 # far away: no hold


def test_only_what_the_screen_shows_counts_as_a_change():
    preview = _load_preview()

    def sigs(name, **changes):
        state = dict(preview.sample_state(name), **changes)
        return ppd.PhotoPainterScreen.signatures(state)

    def counts(name, **values):
        return dict(preview.sample_state(name)["counts"], **values)

    # the System screen: not Ragnar's remarks or the counters, but its own facts
    system = sigs("system")
    assert sigs("system", says="Something else", status="SSHBruteforce") == system
    assert sigs("system", counts=counts("system", crednbr=9, portnbr=99)) == system
    assert sigs("system", page_sig=("system", "ragnar", 9, 6, 7, 77))[1] != system[1]
    # the Network screen shows the counters, not the remarks
    network = sigs("network")
    assert sigs("network", says="Something else") == network
    assert sigs("network", counts=counts("network", crednbr=9))[0] != network[0]
    assert sigs("network", counts=counts("network", portnbr=99))[1] != network[1]
    # network diagnostics: its own facts and the header, nothing else
    netdiag = sigs("netdiag")
    assert sigs("netdiag", says="Something else", counts=counts("netdiag", vulnnbr=5)) == netdiag
    assert sigs("netdiag", page_sig=("netdiag", ("eth0", False)))[1] != netdiag[1]
    assert sigs("netdiag", wifi=False)[0] != netdiag[0]          # the header shows Wi-Fi


def test_system_and_netdiag_screens_watch_their_own_facts(screen, monkeypatch):
    s, sd, mock = screen
    facts = {"hostname": "ragnar", "cpu_temp": 51.0, "mem_used_pct": 40.0,
             "disk_used_pct": 30.0, "uptime": 7200.0}
    monkeypatch.setattr(ppd, "system_facts", lambda: dict(facts))
    s.page = ppd.PAGE_SYSTEM
    first = s._page_signature(ppd.PAGE_SYSTEM, None)
    s._shown_sys = s._sig_sys                         # as refresh() does for the frame drawn
    s._cache = ppd._TTLCache()
    facts.update(cpu_temp=55.5, mem_used_pct=49.0, uptime=7300.0)      # moved less than 5/10
    assert s._page_signature(ppd.PAGE_SYSTEM, None) == first
    s._cache = ppd._TTLCache()
    facts.update(cpu_temp=49.5)                       # wobbling across 50 is no change either
    assert s._page_signature(ppd.PAGE_SYSTEM, None) == first
    s._cache = ppd._TTLCache()
    facts.update(cpu_temp=56.0)                                       # 5 degrees from the frame
    assert s._page_signature(ppd.PAGE_SYSTEM, None) != first
    s._cache = ppd._TTLCache()
    facts.update(cpu_temp=51.0)
    assert s._page_signature(ppd.PAGE_SYSTEM, None) == first
    sd.config["photopainter_quiet_hours"] = "23:00-07:00"              # a row on this screen
    assert s._page_signature(ppd.PAGE_SYSTEM, None) != first
    assert s._page_signature(ppd.PAGE_DASHBOARD, None) is None
    # netdiag reads display.py's diagnostics, at most every NETDIAG_SIG_TTL s
    calls = []
    monkeypatch.setattr(s, "_netdiag", lambda: calls.append(1) or {
        "data": {"eth": {"name": "eth0", "link_detected": True, "ipv4": ["10.0.0.5/24"]}},
        "wifi": {"ssid": "Office", "signal": -60}})
    sig = s._page_signature(ppd.PAGE_DASHBOARD, ppd.MODE_NETDIAG)
    assert sig[0] == "netdiag" and "eth0" in sig[1] and ("10.0.0.5/24",) in sig[1]
    assert s._page_signature(ppd.PAGE_DASHBOARD, ppd.MODE_NETDIAG) == sig and len(calls) == 1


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
    assert keys.active_pins() == {"key2": 6}           # what the System screen shows


def test_key_pins_from_config():
    assert ppb.PhotoPainterKeys.from_config({}).pins == {"key1": 5, "key2": 6}
    keys = ppb.PhotoPainterKeys.from_config({"photopainter_key1_gpio": -1,
                                             "photopainter_key2_gpio": "13",
                                             "photopainter_keys_pull_up": False})
    assert keys.pins == {"key1": None, "key2": 13} and keys.pull_up is False
    assert ppb.PhotoPainterKeys.from_config({"photopainter_key1_gpio": "x"}).pins["key1"] == 5
    assert ppb.PhotoPainterKeys.from_config({"photopainter_keys_pull_up": "false"}).pull_up is False
    assert ppb.PhotoPainterKeys.from_config({"photopainter_keys_pull_up": "on"}).pull_up is True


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


def test_a_restart_keeps_the_gap_and_quiet_hours(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(ppd, "primary_ip", lambda: None)
    quiet = []
    monkeypatch.setattr(ppd, "in_quiet_hours", lambda window, when: bool(quiet))
    sd = _shared(tmp_path, datadir=str(tmp_path / "data"))
    state_file = tmp_path / "data" / ppd.STATE_FILE

    def new_screen():
        mock = board.MockPhotoPainter(out_dir="")
        return ppd.PhotoPainterScreen(shared_data=sd, epd=ink.EPD(backend=mock)), mock

    s, mock = new_screen()
    assert s.tick(now=1000.0) and s.last_reason == "first frame"     # nothing known: at once
    recorded = ppd.read_last_refresh(str(state_file))
    assert recorded is not None and abs(recorded - ppd.time.time()) < 60
    # Ragnar restarts a minute later: the first frame waits for the 180 s gap
    ppd.write_last_refresh(str(state_file), ppd.time.time() - 60)
    s, mock = new_screen()
    assert not s.tick(now=5000.0) and not mock.frames
    assert not s.tick(now=5000.0 + 110)
    assert s.tick(now=5000.0 + 125) and s.last_reason == "first frame"
    # ...and in quiet hours it waits for them to end
    ppd.write_last_refresh(str(state_file), ppd.time.time() - 3600)
    quiet.append(True)
    s, mock = new_screen()
    assert not s.tick(now=9000.0) and not mock.frames
    s.handle_key("key1")                                             # a key still works
    assert s.tick(now=9001.0) and s.last_reason == "key press"
    # a record a day old, or one that cannot be read, is no record
    quiet.clear()
    ppd.write_last_refresh(str(state_file), ppd.time.time() - 25 * 3600)
    s, mock = new_screen()
    assert s.tick(now=1000.0) and s.last_reason == "first frame"
    state_file.write_text("{not json")
    s, mock = new_screen()
    assert s.tick(now=1000.0) and s.last_reason == "first frame"
    assert not list((tmp_path / "data").glob("*.tmp*"))


def test_without_a_data_folder_nothing_is_recorded(screen, tmp_path):
    s, sd, mock = screen
    assert s.tick(now=1000.0)
    assert not list(tmp_path.rglob(ppd.STATE_FILE))


def test_key_presses_are_limited_to_three_refreshes_in_three_minutes(screen):
    s, sd, mock = screen
    assert s.tick(now=1000.0)
    t = 1010.0
    for _ in range(ppd.KEY_BURST):
        s.handle_key("key1")
        assert s.tick(now=t) and s.last_reason == "key press"
        t += 10
    s.handle_key("key2")                                   # a fourth waits...
    assert not s.tick(now=t) and s._key_request
    assert not s.tick(now=1010.0 + ppd.MIN_GAP_FLOOR - 1)
    assert s.tick(now=1010.0 + ppd.MIN_GAP_FLOOR) and s.last_reason == "key press"
    assert s.page == ppd.PAGE_NETWORK and len(mock.frames) == 1 + ppd.KEY_BURST + 1


def test_no_refresh_starts_while_ragnar_stops(screen):
    s, sd, mock = screen
    sd.display_should_exit = True
    s.handle_key("key1")
    assert not s.tick(now=1000.0) and not mock.frames and s.renders == 0


def test_the_system_screen_tells_the_truth_about_keys_and_quiet_hours(screen):
    s, sd, mock = screen
    assert s.keys_text({"key1": 5, "key2": 6}) == "KEY1 refresh, KEY2 next"
    assert s.keys_text({"key2": 6}) == "KEY2 only (next screen)"
    assert s.keys_text({"key1": 5}) == "KEY1 only (refresh)"
    assert s.keys_text({}) == "unavailable" and s.keys_text(None, enabled=False) == "off"
    s.page = ppd.PAGE_SYSTEM
    sd.config["photopainter_quiet_hours"] = "11pm-7am"
    state = s.collect_state()
    assert state["quiet"] == "11pm-7am" and state["keys"] == {} and state["keys_enabled"]
    assert ink.is_palette_exact(s.render(state)) and not s.overflow


def test_an_unreadable_quiet_hours_value_is_logged_once(screen, monkeypatch):
    s, sd, mock = screen
    warnings = []
    monkeypatch.setattr(ppd.logger, "warning", warnings.append)
    sd.config["photopainter_quiet_hours"] = "late"
    assert s._quiet_window() is None and s._quiet_window() is None
    assert len(warnings) == 1 and "late" in warnings[0]
    sd.config["photopainter_quiet_hours"] = "23-7"
    assert s._quiet_window() == (1380, 420) and len(warnings) == 1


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


def _red_in_footer(image):
    """True when the footer band of a frame (or of the paper-coloured web
    preview) has red in it: the panel error is the only red there."""
    rgb = image.convert("RGB")
    band = rgb.crop((0, rgb.height - 38, rgb.width, rgb.height))
    return bool(_colours(band) & {ink.RED, ink.PREVIEW_PALETTE[3]})


def test_the_panel_error_shows_in_the_preview_never_on_the_panel(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(ppd, "primary_ip", lambda: "192.168.1.42")
    monkeypatch.setattr(ink, "BUSY_TIMEOUT_RESET_S", 0.02)
    mock = StuckBusy(out_dir="")
    s = ppd.PhotoPainterScreen(shared_data=_shared(tmp_path), epd=ink.EPD(backend=mock))
    preview = tmp_path / "screen.png"
    assert s.tick(now=1000.0) and s.panel_error
    assert _red_in_footer(Image.open(preview))               # the web preview says what failed
    assert s.collect_state()["panel"]["error"] is None       # the frame itself never does
    assert s.panel_refreshes == 0 and s.renders == 1
    mock.fail = False
    s.handle_key("key1")
    assert s.tick(now=1010.0) and s.panel_error is None
    assert not _red_in_footer(mock.frames[-1])               # what the paper shows
    assert not _red_in_footer(Image.open(preview))           # error gone from the preview too
    assert s.panel_refreshes == 1 and s.renders == 2


def test_the_footer_never_overlaps(screen):
    s, sd, mock = screen
    font = s.font("regular", 17)
    now = datetime(2026, 12, 2, 14, 37)
    address = s.font("mono", 17).getlength("192.168.100.200:8000")
    for w in (800, 480):
        room = (w - 14) - (14 + address + 16)
        for where in ("Dashboard 1/3", "Network diagnostics", "Wardriving 1/3"):
            for error in (None, "e-Paper BUSY stayed low for 10s during reset (panel missing)"):
                right, shown = s.footer_texts(font, room, where, now, error)
                used = font.getlength(right) + (16 + font.getlength(shown) if shown else 0)
                assert used <= room, (w, where, error, right, shown)
                if error and w == 800:
                    assert right.endswith("Updated 14:37") and shown.startswith("Panel: ")
                if error and w == 480:
                    assert shown and shown.startswith("Panel: ")     # the error wins in portrait
    # the whole footer renders in portrait with an error, in the six inks
    sd.screen_reversed = 90
    state = s.collect_state()
    state["panel"] = dict(state["panel"], error="e-Paper BUSY stayed low")
    assert ink.is_palette_exact(s.render(state)) and not s.overflow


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
        assert not mock.powered                     # asleep from the start
        s.epd.init()                                # as if the stop came mid-refresh
        sd.display_should_exit = True
        return False

    monkeypatch.setattr(s, "tick", tick)
    s.run()
    assert calls == [None]
    assert not mock.powered and mock.commands[-2:] == [0x02, 0x07]    # and asleep at the end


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
    # upstream's default display stays: the PhotoPainter is chosen at install
    assert shared.DEFAULT_EPD_TYPE == defaults["epd_type"] == "epd2in13_V4"
    assert defaults["photopainter_quiet_hours"] == ""
    policy = ppd.RefreshPolicy.from_config(defaults)
    assert (policy.interval, policy.min_gap, policy.max_age) == (300, 180, 21600)
    assert ppb.PhotoPainterKeys.from_config(defaults).pins == {"key1": 5, "key2": 6}
    assert defaults["photopainter_keys_enabled"] is True


def test_shared_puts_the_panel_to_sleep_after_its_start_up_check(fast, monkeypatch):
    import shared
    mock = board.MockPhotoPainter(out_dir="")
    epd = ink.EPD(backend=mock)

    class Helper:
        def __init__(self, epd_type):
            assert epd_type == "epd7in3e"
            self.epd = epd

        def init_full_update(self):
            assert self.epd.init() == 0

    monkeypatch.setattr(shared, "EPDHelper", Helper)
    sd = shared.SharedData.__new__(shared.SharedData)
    sd.config = {"epd_type": "epd7in3e"}
    sd._pager_mode = sd._headless_mode = False
    sd.initialize_epd_display()
    assert sd.epd_helper.epd is epd and (sd.width, sd.height) == (800, 480)
    assert 0xAA in mock.commands                       # it was checked...
    assert not mock.powered and mock.commands[-2:] == [0x02, 0x07]   # ...and left asleep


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


def test_the_pwnagotchi_swap_leaves_the_photopainter_panel_alone(monkeypatch):
    try:
        import webapp_modern as webapp
    except Exception as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"webapp_modern unimportable here: {exc}")

    class Helper:
        def display_full(self, image):
            raise AssertionError("a refresh would still run while Ragnar stops")

    monkeypatch.setattr(webapp.shared_data, "config", {"epd_type": "epd7in3e"}, raising=False)
    monkeypatch.setattr(webapp.shared_data, "epd_helper", Helper(), raising=False)
    monkeypatch.setattr(webapp.shared_data, "display_instance", object(), raising=False)
    webapp._show_epaper_transition("Switching to Pwnagotchi...")


@pytest.mark.parametrize("value", ["late", "11pm-7am", "25:00-07:00", "10:00-10:00"])
def test_the_web_ui_refuses_quiet_hours_it_cannot_read(monkeypatch, value):
    try:
        import webapp_modern as webapp
    except Exception as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"webapp_modern unimportable here: {exc}")
    saved = []
    monkeypatch.setattr(webapp.shared_data, "save_config", lambda *a, **k: saved.append(1))
    before = dict(webapp.shared_data.config)
    payload, status = webapp._apply_config_update({"photopainter_quiet_hours": value})
    assert status == 400 and not payload["success"] and "24-hour clock" in payload["error"]
    assert not saved and webapp.shared_data.config == before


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
    # the PhotoPainter: time to finish a refresh, and its supply off after a stop
    photopainter = epd_type == "epd7in3e"
    assert ("TimeoutStopSec=30\n" in text) is photopainter
    assert ("TimeoutStopSec=5\n" in text) is not photopainter
    power_off = f"ExecStopPost=-/usr/bin/systemd-cat -t ragnar-photopainter /usr/bin/python3 {install}/photopainter_display.py --power-off"
    assert (power_off in text) is photopainter
    assert text.index("[Service]") < text.index("TimeoutStopSec") < text.index("[Install]")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_display_mode_leaving_the_photopainter_keeps_its_stop_settings_once(tmp_path):
    """The Ragnar that stops right after a switch still drives the panel and
    stops under the new unit: it keeps the 30 s (and, headless on the same
    board, the power-off); the switch after that goes back to 5 s."""
    unit = tmp_path / "ragnar.service"
    unit.write_text("")
    install = tmp_path / "Ragnar"
    install.mkdir()
    env = dict(os.environ, RAGNAR_PATH=str(install), RAGNAR_UNIT=str(unit),
               PATH=os.path.dirname(sys.executable) + ":/usr/bin:/bin")

    def switch(*args):
        out = subprocess.run(["bash", os.path.join(REPO, "scripts", "set_display_mode.sh"), *args,
                              "--no-restart"], capture_output=True, text=True, env=env, timeout=60)
        assert out.returncode == 0, out.stdout + out.stderr
        return unit.read_text()

    power_off = "photopainter_display.py --power-off"
    switch("display", "epd7in3e")
    text = switch("headless")
    assert power_off in text and "TimeoutStopSec=30\n" in text
    text = switch("display", "epd2in13_V4")
    assert power_off not in text and "TimeoutStopSec=30\n" in text
    text = switch("display", "epd2in13_V4")
    assert power_off not in text and "TimeoutStopSec=5\n" in text


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_installhead_switches_the_stop_settings_both_ways(tmp_path):
    unit = tmp_path / "ragnar.service"
    unit.write_text("[Unit]\nDescription=ragnar Service\n\n[Service]\n"
                    "ExecStart=/usr/bin/python3 -OO /home/ragnar/Ragnar/Ragnar.py\n"
                    "TimeoutStopSec=5\nKillMode=mixed\n\n[Install]\nWantedBy=multi-user.target\n")

    def switch(selected):
        mode = "headless" if selected == "headless" else "display"
        script = ('set -e; RAGNAR_UNIT="$1"; ragnar_PATH=/home/ragnar/Ragnar; SELECTED="$2"; '
                  'eval "$(sed -n \'/^set_unit_stop() {/,/^}/p\' "$3")"; set_unit_stop "$4"')
        out = subprocess.run(["bash", "-c", script, "x", str(unit), selected,
                              os.path.join(REPO, "installhead.sh"), mode],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        return unit.read_text()

    power_off = ("ExecStopPost=-/usr/bin/systemd-cat -t ragnar-photopainter /usr/bin/python3 /home/ragnar/Ragnar/"
                 "photopainter_display.py --power-off")
    for _ in range(2):                                   # twice: no duplicate lines
        text = switch("epd7in3e")
        assert text.count(power_off) == 1 and text.count("TimeoutStopSec=30\n") == 1
        assert "TimeoutStopSec=5\n" not in text
    # headless on the same board keeps the panel's power-off
    text = switch("headless")
    assert text.count(power_off) == 1 and text.count("TimeoutStopSec=30\n") == 1
    # another screen: the stop right after still gets the 30 s, then back to 5 s
    text = switch("epd7in3e")
    text = switch("epd2in13_V4")
    assert power_off not in text and text.count("TimeoutStopSec=30\n") == 1
    text = switch("epd2in13_V4")
    assert power_off not in text and text.count("TimeoutStopSec=5\n") == 1
    assert "TimeoutStopSec=30" not in text


def test_installer_writes_the_photopainter_stop_settings():
    sh = _read("install_ragnar.sh")
    assert "TimeoutStopSec=${stop_timeout}" in sh and "\n${stop_post}\n" in sh
    assert ('stop_post="ExecStopPost=-/usr/bin/systemd-cat -t ragnar-photopainter /usr/bin/python3 /home/ragnar/Ragnar/'
            'photopainter_display.py --power-off"') in sh
    # an existing install without this fork's files is not used for the PhotoPainter
    check = sh.index('[ ! -f "$dir/photopainter_display.py" ] || '
                     '[ ! -f "$dir/resources/waveshare_epd/epd7in3e.py" ]')
    assert check < sh.index("clean_exit 1", check)
    # checked on an existing tree as found, before a tarball install is reattached
    # (which would add this fork's files to upstream's code) ...
    existing = sh.index('photopainter_guard Ragnar\n')
    assert check < existing < sh.index('Using existing ragnar directory', existing) \
        < sh.index('git init -q Ragnar', existing)
    # ... and on the tree that is finally used
    assert sh.index("cd Ragnar", existing) < sh.index("photopainter_guard .\n", existing)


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


def test_keys_row_says_off_when_both_pins_are_off(screen):
    s, sd, mock = screen
    sd.config.update(photopainter_key1_gpio=-1, photopainter_key2_gpio=-1)
    s.page = ppd.PAGE_SYSTEM
    state = s.collect_state()
    assert state["keys_enabled"] is False
    assert s.keys_text(state["keys"], state["keys_enabled"]) == "off"


def test_refresh_age_uses_the_monotonic_clock_within_a_boot(tmp_path, monkeypatch):
    path = str(tmp_path / "photopainter_state.json")
    ppd.write_last_refresh(path)
    # the wall clock jumps two days ahead (NTP at boot): still a fresh refresh
    real = time.time
    monkeypatch.setattr(ppd.time, "time", lambda: real() + 2 * 86400)
    assert ppd.refresh_age(path) < 60
    # another boot: only the wall clock can tell
    monkeypatch.setattr(ppd, "_boot_id", lambda: "another-boot")
    assert ppd.refresh_age(path) > 86400
    # a record in the future counts as just now, for the CLI as for the loop
    monkeypatch.setattr(ppd.time, "time", lambda: real() - 3600)
    assert ppd.refresh_age(path) == 0.0
    waited = []
    monkeypatch.setattr(ppd.time, "sleep", waited.append)
    ppd._keep_the_gap(path)
    assert waited == [ppd.MIN_GAP_FLOOR]


def test_a_failed_refresh_still_counts_towards_the_gap(screen, tmp_path, monkeypatch):
    s, sd, mock = screen
    path = str(tmp_path / "photopainter_state.json")
    monkeypatch.setattr(s, "_state_path", lambda: path)

    def broken(_buf):
        raise ppd.ink.EPDBusyTimeout("the panel did not answer")
    monkeypatch.setattr(s.epd, "display", broken)
    assert s._push(s.render(s.collect_state()), "test") is False
    assert ppd.refresh_age(path) < 60


def test_no_panel_refresh_once_ragnar_is_stopping(screen):
    s, sd, mock = screen
    state = s.cheap_state()
    sd.display_should_exit = True
    s.refresh(state, "changed", now=1000.0)
    assert s.panel_refreshes == 0 and s.renders == 1
