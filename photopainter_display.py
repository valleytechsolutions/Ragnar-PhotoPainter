#!/usr/bin/env python3
# photopainter_display.py
"""
Ragnar's screens for the Waveshare RPi Zero PhotoPainter.

The PhotoPainter's 7.3" e-Paper (E) panel shows six inks (black, white,
yellow, red, blue, green) at 800x480, but every change is a full refresh that
flashes for about twelve seconds, and there is no partial refresh. Ragnar's
usual loop (redraw every second, twice) would keep it flashing forever, so on
this panel display.py hands over to PhotoPainterScreen, which:

  * draws frames made for the panel: large type, and the six inks used for
    meaning -- red for vulnerabilities and problems, green for credentials and
    good state, blue for network facts, yellow for highlights -- with the
    character in colour, using a clean ordered dither;
  * refreshes the panel only when what it would show has changed, at most
    every photopainter_refresh_interval seconds (default 300), never closer
    together than photopainter_min_refresh_gap (default and floor 180, the
    least Waveshare recommends between refreshes), and at least every
    photopainter_max_refresh_age seconds (default 6 h, at most 24 h: Waveshare
    asks for a refresh at least once a day); new credentials or
    vulnerabilities, Wi-Fi loss and similar changes go out as soon as the
    minimum gap allows; photopainter_quiet_hours ("23:00-07:00") holds
    automatic refreshes overnight (but not the once-a-day one);
  * answers the board's keys at once: KEY1 refreshes now, KEY2 shows the next
    screen (hold it for the dashboard) -- see photopainter_buttons.py;
  * puts the panel into deep sleep with its supply switched off between
    refreshes;
  * writes every frame it shows to the web UI's screen.png, in colours close
    to how the paper looks, so the web preview shows what the panel shows.

Screens: Dashboard, Network (hosts and loot), System. Wardriving and the
network-diagnostic mode take over the dashboard while they run.

Every frame is drawn with the six inks only (text without anti-aliasing,
sprites pre-dithered), so the driver maps it to the panel 1:1.
"""

import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

from resources.waveshare_epd import epd7in3e as ink

try:
    from logger import Logger
    logger = Logger(name="photopainter_display.py", level=logging.DEBUG)
except Exception:  # pragma: no cover - standalone use
    logger = logging.getLogger("photopainter_display")

EPD_TYPE = "epd7in3e"

BLACK, WHITE, YELLOW, RED, BLUE, GREEN = ink.PALETTE

PAGE_DASHBOARD = "dashboard"
PAGE_NETWORK = "network"
PAGE_SYSTEM = "system"
PAGES = (PAGE_DASHBOARD, PAGE_NETWORK, PAGE_SYSTEM)
PAGE_TITLES = {PAGE_DASHBOARD: "Dashboard", PAGE_NETWORK: "Network", PAGE_SYSTEM: "System"}

MODE_WARDRIVING = "wardriving"
MODE_NETDIAG = "netdiag"

DEFAULT_REFRESH_INTERVAL = 300
DEFAULT_MIN_REFRESH_GAP = 180
DEFAULT_MAX_REFRESH_AGE = 6 * 3600
# Waveshare's 7.3inch e-Paper (E) manual (Precautions): refresh no more often
# than every 180 s, refresh at least once every 24 hours, and keep the panel
# asleep or unpowered in between (it is damaged by staying in its high-voltage
# state).
MIN_GAP_FLOOR = 180           # automatic refreshes never come closer than this
MAX_REFRESH_AGE_CAP = 24 * 3600   # ...nor further apart, even in quiet hours
KEY_REFRESH_GAP = 5           # a key press may refresh this soon after the last one
STATE_POLL_S = 2.0            # how often the (cheap) state is compared
TICK_S = 0.2
WARMUP_TIMEOUT_S = 60
PANEL_RETRY_S = (60, 120, 300, 600, 1800)
WEB_PORT = 8000

COUNT_KEYS = ("targetnbr", "portnbr", "vulnnbr", "crednbr", "zombiesnbr",
              "datanbr", "networkkbnbr", "attacksnbr", "coinnbr", "levelnbr")

# Dashboard tiles: (count key, label, icon, colour, filled when > 0)
STAT_TILES = (
    ("targetnbr", "Hosts", "target", BLUE, False),
    ("portnbr", "Ports", "port", BLUE, False),
    ("vulnnbr", "Vulns", "vuln", RED, True),
    ("crednbr", "Creds", "cred", GREEN, True),
    ("zombiesnbr", "Zombies", "zombie", RED, True),
    ("networkkbnbr", "Known", "networkkb", BLUE, False),
    ("datanbr", "Loot", "data", GREEN, False),
    ("attacksnbr", "Attacks", "attacks", BLACK, False),
    ("coinnbr", "Coins", "money", YELLOW, False),
    ("levelnbr", "Level", "level", YELLOW, False),
)

CRED_SERVICES = (("SSH", "sshfile"), ("SMB", "smbfile"), ("FTP", "ftpfile"),
                 ("Telnet", "telnetfile"), ("RDP", "rdpfile"), ("SQL", "sqlfile"))

FONT_FILES = {
    "title": "Viking.TTF",
    "bold": "ArialB.TTF",
    "regular": "Arial.ttf",
    "mono": "DejaVuSansMono.ttf",
    "fun": "Cartoon.ttf",
}


# ── small helpers ────────────────────────────────────────────────────────────

def cfg_number(config, key, default, lo=None, hi=None):
    """A numeric config value, tolerant of strings and junk, clamped."""
    try:
        value = float(config.get(key, default))
        if value != value:          # NaN
            raise ValueError
    except (TypeError, ValueError):
        value = float(default)
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def cfg_bool(config, key, default):
    value = config.get(key, default)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


_QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse_quiet_hours(text):
    """'23:00-07:00' -> (start_minute, end_minute); None when empty/invalid."""
    if not text:
        return None
    match = _QUIET_RE.match(str(text))
    if not match:
        return None
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        return None
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if start == end:
        return None
    return start, end


def in_quiet_hours(window, when):
    """True when `when` (a datetime) falls inside the quiet window."""
    if window is None:
        return False
    start, end = window
    minute = when.hour * 60 + when.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end          # wraps past midnight


class RefreshPolicy:
    """When the panel may refresh. Pure logic, times in seconds."""

    def __init__(self, interval=DEFAULT_REFRESH_INTERVAL, min_gap=DEFAULT_MIN_REFRESH_GAP,
                 max_age=DEFAULT_MAX_REFRESH_AGE):
        self.min_gap = min(MAX_REFRESH_AGE_CAP, max(MIN_GAP_FLOOR, float(min_gap)))
        self.interval = min(MAX_REFRESH_AGE_CAP, max(self.min_gap, float(interval)))
        self.max_age = min(MAX_REFRESH_AGE_CAP, max(self.interval, float(max_age)))

    @classmethod
    def from_config(cls, config):
        return cls(
            interval=cfg_number(config, "photopainter_refresh_interval", DEFAULT_REFRESH_INTERVAL,
                                lo=MIN_GAP_FLOOR, hi=24 * 3600),
            min_gap=cfg_number(config, "photopainter_min_refresh_gap", DEFAULT_MIN_REFRESH_GAP,
                               lo=MIN_GAP_FLOOR, hi=24 * 3600),
            max_age=cfg_number(config, "photopainter_max_refresh_age", DEFAULT_MAX_REFRESH_AGE,
                               lo=MIN_GAP_FLOOR, hi=MAX_REFRESH_AGE_CAP),
        )

    def decide(self, now, last_refresh, changed, urgent=False, key=False, quiet=False):
        """(refresh?, reason). `last_refresh` is when the last refresh ended."""
        if last_refresh is None:
            return True, "first frame"
        since = now - last_refresh
        if key:
            return since >= KEY_REFRESH_GAP, "key press"
        if since >= MAX_REFRESH_AGE_CAP:
            return True, "periodic"         # once a day, quiet hours or not
        if quiet:
            return False, "quiet hours"
        if since >= self.max_age:
            return True, "periodic"
        if not changed:
            return False, "unchanged"
        if urgent and since >= self.min_gap:
            return True, "important change"
        if since >= self.interval:
            return True, "changed"
        return False, "waiting"


_STATUS_FIXED = {
    "NetworkScanner": ("Network scan", BLUE),
    "NmapVulnScanner": ("Vulnerability scan", BLUE),
    "LynisPentestSSH": ("Lynis audit over SSH", BLUE),
    "AirSnitch": ("AirSnitch Wi-Fi check", BLUE),
    "BLEPentest": ("Bluetooth test", BLUE),
    "BLE": ("Bluetooth scan", BLUE),
    "LogStandalone": ("Logging", BLACK),
    "LogStandalone2": ("Logging", BLACK),
}


def describe_status(status):
    """Orchestrator status -> (words for the chip, ink)."""
    s = str(status or "IDLE").strip() or "IDLE"
    if s.upper() == "IDLE":
        return "Idle", GREEN
    if s in _STATUS_FIXED:
        return _STATUS_FIXED[s]
    match = re.match(r"^(SSH|SMB|FTP|RDP|SQL|Telnet)Bruteforce$", s)
    if match:
        return f"Brute-forcing {match.group(1)}", RED
    match = re.match(r"^Steal(Files|Data)(\w+)$", s)
    if match:
        return f"Looting {match.group(1).lower()} ({match.group(2)})", YELLOW
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s), BLACK


def ink_on(colour):
    """Text colour that reads on a fill of `colour`."""
    return BLACK if colour in (WHITE, YELLOW, GREEN) else WHITE


def fmt_count(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    return str(n)


def fmt_duration(seconds):
    seconds = int(max(0, seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def ellipsize(font, text, max_w):
    text = str(text if text is not None else "")
    if font.getlength(text) <= max_w:
        return text
    while text and font.getlength(text + "...") > max_w:
        text = text[:-1]
    return (text.rstrip() + "...") if text else ""


def wrap_text(font, text, max_w, max_lines):
    """Word-wrap to at most max_lines; overlong words are broken, and a cut
    last line ends in '...'. Returns (lines, everything_fitted)."""
    words = str(text or "").split()
    lines, current = [], ""
    while words:
        word = words[0]
        candidate = f"{current} {word}".strip()
        if font.getlength(candidate) <= max_w:
            current = candidate
            words.pop(0)
            continue
        if not current:                              # a single word wider than the box
            cut = len(word)
            while cut > 1 and font.getlength(word[:cut]) > max_w:
                cut -= 1
            current = word[:cut]
            words[0] = word[cut:]
        lines.append(current)
        current = ""
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
        current = ""
    fitted = not words and not current
    if not fitted and lines:
        lines[-1] = ellipsize(font, lines[-1] + " ...", max_w)
    return lines, fitted


def _read_first(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


class _TTLCache:
    def __init__(self):
        self._data = {}

    def get(self, key, ttl, fetch):
        now = time.monotonic()
        hit = self._data.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        try:
            value = fetch()
        except Exception as exc:
            logger.debug(f"PhotoPainter: {key} unavailable: {exc}")
            value = hit[1] if hit else None
        self._data[key] = (now, value)
        return value


# ── system facts (read at render time, cached) ─────────────────────────────

def primary_ip():
    """The address other machines reach this one on (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(0.5)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except OSError:
        ip = None
    finally:
        s.close()
    if ip and not ip.startswith("127."):
        return ip
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=2).stdout
        for token in out.split():
            if "." in token and not token.startswith("127."):
                return token
    except Exception:
        pass
    return None


def system_facts():
    facts = {"hostname": socket.gethostname()}
    up = _read_first("/proc/uptime")
    if up:
        try:
            facts["uptime"] = float(up.split()[0])
        except ValueError:
            pass
    temp = _read_first("/sys/class/thermal/thermal_zone0/temp")
    if temp and temp.lstrip("-").isdigit():
        facts["cpu_temp"] = int(temp) / 1000.0
    try:
        facts["load"] = os.getloadavg()[0]
    except OSError:
        pass
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                name, _, rest = line.partition(":")
                info[name] = int(rest.split()[0])
        total, avail = info.get("MemTotal"), info.get("MemAvailable")
        if total and avail is not None:
            facts["mem_used_pct"] = 100.0 * (total - avail) / total
            facts["mem_total_mb"] = total / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    try:
        du = shutil.disk_usage("/")
        facts["disk_used_pct"] = 100.0 * du.used / du.total
        facts["disk_free_gb"] = du.free / 1e9
    except OSError:
        pass
    return facts


def ragnar_version(repo_dir):
    try:
        out = subprocess.run(["git", "-C", repo_dir, "log", "-1", "--format=%h %cs"],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return None


# ── the screen ───────────────────────────────────────────────────────────────

class PhotoPainterScreen:
    """Owns the PhotoPainter panel for display.py (see the module docstring).

    `display` is display.Display (for its data fetchers and the panel helper);
    it may be None when only rendering (tests, the preview tool), in which case
    `shared_data` must be given.
    """

    def __init__(self, display=None, shared_data=None, epd=None):
        self.d = display
        self.sd = shared_data if shared_data is not None else display.shared_data
        self.repo_dir = os.path.dirname(os.path.abspath(__file__))
        fontdir = getattr(self.sd, "fontdir", None) or os.path.join(self.repo_dir, "resources", "fonts")
        self.fontdir = fontdir
        self.staticpicdir = getattr(self.sd, "staticpicdir", None) or os.path.join(
            self.repo_dir, "resources", "images", "static")
        self._fonts = {}
        self._icons = {}
        self._sprites = {}
        self._cache = _TTLCache()
        self.page = PAGE_DASHBOARD
        self.keys = None
        self._keys_cfg = None            # key settings the keys were set up with
        self.epd = epd if epd is not None else self._panel_from_display()
        self._last_refresh = None
        self._shown_sigs = None
        self._key_request = False
        self._next_poll = 0.0
        self._panel_failures = 0
        self._panel_retry_at = 0.0
        self._panel_stale = False       # the panel missed a frame (failure / back-off)
        self.panel_error = None
        self.refreshes = 0
        self.overflow = []              # rows a layout had to leave out (see draw_rows)
        self.last_reason = None
        self.started = time.time()

    # -- setup ----------------------------------------------------------------

    def _panel_from_display(self):
        """The driver behind display.py's EPD helper. display.py's
        _NullEPDHelper answers every attribute with a lambda, so check for
        the real thing.

        When shared.py's start-up init failed (the panel was slow to answer,
        SPI was busy, ...) a driver of our own is used instead: every refresh
        initialises the panel again and failures back off (PANEL_RETRY_S),
        so a panel that comes good is picked up without a restart. None in
        headless and Pager mode (only the web preview is updated then).
        """
        if self.d is None:
            return None
        helper = getattr(self.d, "epd_helper", None)
        epd = getattr(helper, "epd", None) if helper is not None else None
        if epd is not None and callable(getattr(epd, "getbuffer", None)) \
                and getattr(epd, "width", None) == 800 and getattr(epd, "height", None) == 480:
            return epd
        if getattr(self.sd, "_headless_mode", False) or getattr(self.sd, "_pager_mode", False):
            return None
        logger.warning("PhotoPainter: the panel did not start with Ragnar; "
                       "trying again at each refresh")
        try:
            return ink.EPD()
        except Exception as exc:
            logger.error(f"PhotoPainter: no panel driver: {exc}")
            return None

    def _keys_settings(self):
        cfg = self.sd.config
        return (cfg_bool(cfg, "photopainter_keys_enabled", True),
                str(cfg.get("photopainter_key1_gpio", 5)), str(cfg.get("photopainter_key2_gpio", 6)),
                cfg_bool(cfg, "photopainter_keys_pull_up", True))

    def _start_keys(self):
        self._keys_cfg = self._keys_settings()
        cfg = self.sd.config
        if not cfg_bool(cfg, "photopainter_keys_enabled", True):
            logger.info("PhotoPainter keys disabled (photopainter_keys_enabled=false)")
            return
        try:
            from photopainter_buttons import PhotoPainterKeys
            keys = PhotoPainterKeys.from_config(cfg)
            if keys.start():
                self.keys = keys
            else:
                logger.info("PhotoPainter keys not available - the screen runs on its timer only")
        except Exception as exc:
            logger.warning(f"PhotoPainter keys unavailable: {exc}")

    def _sync_keys(self):
        """Key settings changed in the web UI apply without a restart."""
        if self._keys_cfg is None or self._keys_settings() == self._keys_cfg:
            return
        logger.info("PhotoPainter key settings changed - setting the keys up again")
        if self.keys is not None:
            self.keys.stop()
            self.keys = None
        self._start_keys()

    # -- main loop --------------------------------------------------------------

    def run(self):
        logger.info("PhotoPainter screen started (%s)" % ("panel" if self.epd is not None
                                                          else "no panel - web preview only"))
        self._panel_to_sleep()
        self._start_keys()
        self._wait_for_warmup()
        try:
            while not self._should_exit():
                try:
                    self.tick()
                except Exception as exc:
                    logger.error(f"PhotoPainter loop error: {exc}")
                    self._sleep(5)
                self._sleep(TICK_S)
        finally:
            if self.keys is not None:
                self.keys.stop()
            logger.info("PhotoPainter screen stopped")

    def _panel_to_sleep(self):
        """shared.py's start-up init leaves the panel powered up; it should
        not sit like that while Ragnar warms up. The first refresh wakes it."""
        if self.epd is None:
            return
        try:
            self.epd.sleep()
        except Exception as exc:
            logger.debug(f"PhotoPainter: panel sleep at start failed: {exc}")

    def _should_exit(self):
        return bool(getattr(self.sd, "display_should_exit", False))

    def _sleep(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._should_exit():
                return
            if self.keys is not None and self.keys.pending():
                return
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))

    def _wait_for_warmup(self):
        """Give Ragnar's data threads a moment so the first refresh is not a
        screen full of zeros (the panel keeps showing its last picture)."""
        deadline = time.monotonic() + WARMUP_TIMEOUT_S
        if hasattr(self.sd, "wait_for_deferred_init"):
            try:
                self.sd.wait_for_deferred_init(timeout=30)
            except Exception:
                pass
        while time.monotonic() < deadline and not self._should_exit():
            if getattr(self.sd, "ragnarstatustext2", "Awakening...") not in ("Awakening...", ""):
                return
            if self.keys is not None and self.keys.pending():
                return
            time.sleep(0.5)

    def tick(self, now=None):
        """One pass: handle keys, compare the state, refresh when due."""
        now = time.monotonic() if now is None else now
        if self.keys is not None:
            for event in self.keys.poll_events():
                self.handle_key(event)
        if not self._key_request and now < self._next_poll:
            return False
        self._next_poll = now + STATE_POLL_S
        self._sync_keys()
        if self.d is not None:
            # What display.py's own loop does each pass: a new remark every
            # comment_delaymin..max seconds, and ragnarstatustext (which picks
            # the character's frames) following the orchestrator.
            try:
                self.d.display_comment(getattr(self.sd, "ragnarorch_status", "IDLE"))
            except Exception as exc:
                logger.debug(f"PhotoPainter: comment update failed: {exc}")
        state = self.cheap_state()
        sigs = self.signatures(state)
        changed = sigs != self._shown_sigs
        urgent = self._shown_sigs is None or sigs[0] != self._shown_sigs[0]
        cfg = self.sd.config
        quiet = in_quiet_hours(parse_quiet_hours(cfg.get("photopainter_quiet_hours", "")), datetime.now())
        policy = RefreshPolicy.from_config(cfg)
        if self._panel_stale and not self._key_request and not quiet and now >= self._panel_retry_at:
            due, reason = True, "panel retry"
        else:
            due, reason = policy.decide(now, self._last_refresh, changed, urgent,
                                        key=self._key_request, quiet=quiet)
        if not due:
            return False
        self._key_request = False
        self.refresh(state, reason, sigs, now=now)
        return True

    def handle_key(self, event):
        if event in ("key1", "key1_long"):        # a held KEY1 still refreshes
            logger.info("PhotoPainter KEY1: refresh")
        elif event in ("key2", "key2_long"):
            if self._mode() == MODE_NETDIAG:
                logger.info("PhotoPainter KEY2: refresh (network diagnostics has one screen)")
            elif event == "key2":
                self.page = PAGES[(PAGES.index(self.page) + 1) % len(PAGES)]
                logger.info(f"PhotoPainter KEY2: {self.page}")
            else:
                self.page = PAGE_DASHBOARD
                logger.info("PhotoPainter KEY2 held: dashboard")
        else:
            return
        self._key_request = True

    def request_refresh(self):
        """Refresh as soon as the key gap allows (for other modules/tests)."""
        self._key_request = True

    # -- state --------------------------------------------------------------------

    def _mode(self):
        cfg = self.sd.config
        if cfg_bool(cfg, "network_diagnostic_mode", False):
            return MODE_NETDIAG
        if self.d is not None:
            try:
                if self.d._wardriving_active_cheap():
                    return MODE_WARDRIVING
                if cfg_bool(cfg, "wardriving_on_boot", False):
                    import webapp_modern
                    eng = getattr(webapp_modern, "_wardriving_engine", None)
                    if eng is None or getattr(eng, "session", None) is None:
                        return MODE_WARDRIVING          # about to start
            except Exception:
                pass
        return None

    def _battery(self):
        try:
            from ups_hat import battery_source
            src = battery_source(self.sd)
        except Exception:
            src = None
        if src is None:
            return None
        try:
            level = src.get_battery_level()
        except Exception:
            level = None
        if level is None:
            return None
        charging = None
        voltage = None
        current = None
        try:
            charging = src.is_charging()
        except Exception:
            pass
        try:
            voltage = src.get_battery_voltage()
        except Exception:
            pass
        try:
            current = src.get_current_ma() if hasattr(src, "get_current_ma") else None
        except Exception:
            pass
        model = None
        try:
            model = src.get_model() if hasattr(src, "get_model") else None
        except Exception:
            pass
        return {"level": max(0, min(100, int(round(level)))), "charging": charging,
                "voltage": voltage, "current_ma": current, "model": model}

    def _title(self):
        if self.d is not None:
            try:
                return self.d._unit_display_title()
            except Exception:
                pass
        return "RAGNAR"

    def _wardriving_counts(self):
        try:
            import webapp_modern
            eng = getattr(webapp_modern, "_wardriving_engine", None)
            if eng is None:
                return None
            return (int(getattr(eng, "total_networks", 0) or 0),
                    int(getattr(eng, "bt_count", 0) or 0),
                    bool(getattr(eng, "_running", False)))
        except Exception:
            return None

    def cheap_state(self):
        """Everything the refresh decision needs, from memory only."""
        sd = self.sd
        cfg = sd.config
        counts = {}
        for key in COUNT_KEYS:
            try:
                counts[key] = int(getattr(sd, key, 0) or 0)
            except (TypeError, ValueError):
                counts[key] = 0
        mode = self._mode()
        try:
            from shared import normalize_rotation
            rotation = normalize_rotation(getattr(sd, "screen_reversed", cfg.get("screen_reversed", 0)))
        except Exception:
            rotation = int(cfg.get("screen_reversed", 0) or 0) % 360
        quality = getattr(sd, "wifi_signal_quality", None)
        return {
            "page": self.page,
            "mode": mode,
            "title": self._title(),
            "status": getattr(sd, "ragnarorch_status", "IDLE") or "IDLE",
            "says": getattr(sd, "ragnarsays", "") or "",
            "wifi_text": getattr(sd, "ragnarstatustext2", "") or "",
            "wifi": bool(getattr(sd, "wifi_connected", False)),
            "quality": quality if isinstance(quality, (int, float)) else None,
            "ap": bool(getattr(sd, "ap_mode_active", False)),
            "ap_clients": int(getattr(sd, "ap_client_count", 0) or 0),
            "usb": bool(getattr(sd, "usb_active", False)),
            "pan": bool(getattr(sd, "pan_connected", False)),
            "bt": bool(getattr(sd, "bluetooth_active", False)),
            "manual": bool(cfg.get("manual_mode", getattr(sd, "manual_mode", False))),
            "counts": counts,
            "battery": self._battery(),
            "rotation": rotation if rotation in (0, 90, 180, 270) else 0,
            "wardriving": self._wardriving_counts() if mode == MODE_WARDRIVING else None,
        }

    @staticmethod
    def signatures(state):
        """(urgent, normal): a change in `urgent` may refresh after the
        minimum gap, any other change waits for the refresh interval."""
        c = state["counts"]
        bat = state.get("battery") or {}
        level = bat.get("level")
        low = level is not None and level < 15 and not bat.get("charging")
        urgent = (state["page"], state["mode"], state["rotation"], state["wifi"], state["ap"],
                  c["crednbr"], c["vulnnbr"], c["zombiesnbr"], low)
        quality = state.get("quality")
        normal = (state["status"], state["says"], state["wifi_text"],
                  None if quality is None else int(quality) // 25,
                  state["ap_clients"], state["usb"], state["pan"], state["bt"], state["manual"],
                  state["title"], tuple(c[k] for k in COUNT_KEYS),
                  None if level is None else level // 10, bat.get("charging"),
                  state.get("wardriving"))
        return urgent, normal

    def collect_state(self, state=None):
        """The cheap state plus everything only a render needs."""
        state = dict(state if state is not None else self.cheap_state())
        sd = self.sd
        if getattr(sd, "imagegen", None) is None and hasattr(sd, "update_image_randomizer"):
            # display.py's frame thread picks one every few seconds; right
            # after start it may not have yet
            try:
                sd.update_image_randomizer()
            except Exception:
                pass
        state["frame"] = getattr(sd, "imagegen", None)
        state["now"] = datetime.now()
        state["ip"] = self._cache.get("ip", 30, primary_ip)
        state["page_index"] = PAGES.index(state["page"]) + 1
        state["page_count"] = len(PAGES)
        state["panel"] = {"present": self.epd is not None, "error": self.panel_error,
                          "refreshes": self.refreshes,
                          "last_s": getattr(self.epd, "last_refresh_seconds", None)}
        page, mode = state["page"], state["mode"]
        if mode == MODE_NETDIAG:
            state["netdiag"] = self._netdiag()
        elif mode == MODE_WARDRIVING and page == PAGE_DASHBOARD:
            state["wd"] = self._wardriving()
        elif page == PAGE_NETWORK:
            state["hosts"] = self._cache.get("hosts", 60, self._hosts) or []
            state["loot"] = self._cache.get("loot", 60, self._loot) or {}
        elif page == PAGE_SYSTEM:
            state["sys"] = self._cache.get("sys", 20, system_facts) or {}
            state["version"] = self._cache.get("version", 3600, lambda: ragnar_version(self.repo_dir))
            state["keys"] = self.keys.pins if self.keys is not None else None
            state["policy"] = RefreshPolicy.from_config(sd.config)
            state["quiet"] = sd.config.get("photopainter_quiet_hours", "") or ""
        return state

    def _hosts(self):
        db = getattr(self.sd, "db", None)
        if db is None:
            return []
        hosts = []
        for h in db.get_all_hosts() or []:
            # db_manager stores ports comma-separated; older imports used ';'
            ports = [p for p in re.split(r"[,;\s]+", str(h.get("ports") or "")) if p.strip()]
            vulns = str(h.get("vulnerabilities") or "").strip()
            hosts.append({
                "ip": h.get("ip") or "?",
                "name": (h.get("hostname") or h.get("vendor") or "").strip(),
                "status": (h.get("status") or "").lower(),
                "ports": len(ports),
                "vulns": bool(vulns) and vulns.lower() not in ("none", "[]", "{}", "0"),
            })

        def ip_key(ip):
            try:
                return tuple(int(p) for p in ip.split("."))
            except ValueError:
                return (999,)
        hosts.sort(key=lambda h: (h["status"] != "alive", -h["ports"], ip_key(h["ip"])))
        return hosts

    def _loot(self):
        out = {"creds": {}, "loot_files": None, "attack_logs": None,
               "vuln_reports": None, "vuln_hosts": None}
        if self.d is not None:
            disc = self.d._fetch_discovered_data() or {}
            out["creds"] = dict(disc.get("creds") or {})
            out["loot_files"] = disc.get("loot")
            out["attack_logs"] = disc.get("attacks")
            vuln = self.d._fetch_vuln_intel_data() or {}
            out["vuln_reports"] = vuln.get("scans")
            out["vuln_hosts"] = vuln.get("hosts")
        return out

    def _wardriving(self):
        if self.d is None:
            return None
        wd = self.d._get_wardriving_data() or {}
        track, nets, here = [], [], None
        if wd.get("running"):
            try:
                track, nets, here = self.d._wardrive_map_points(wd)
            except Exception:
                pass
        return {"status": wd, "track": track, "nets": nets, "here": here}

    def _netdiag(self):
        if self.d is None:
            return None
        data = self.d._get_cached_page_data("netdiag", self.d._fetch_netdiag_data, ttl=10) or {}
        try:
            wifi = self.d._fetch_wifi_link() or {}
        except Exception:
            wifi = {}
        return {"data": data, "wifi": wifi}

    # -- output -------------------------------------------------------------------

    def refresh(self, state, reason, sigs=None, now=None):
        """Render, mirror to the web preview, and push to the panel.

        After a panel failure the panel is left alone until its back-off
        (PANEL_RETRY_S) ends, then retried; the web preview keeps updating in
        the meantime, and a key press retries at once."""
        now = time.monotonic() if now is None else now
        started = time.monotonic()
        full = self.collect_state(state)
        image = self.render(full)
        self.write_preview(image)
        native = self.to_native(image, full["rotation"])
        if self.epd is not None:
            if reason in ("key press", "panel retry", "first frame") or now >= self._panel_retry_at:
                if not self._push(native, reason):
                    wait = PANEL_RETRY_S[min(self._panel_failures, len(PANEL_RETRY_S)) - 1]
                    self._panel_retry_at = now + (time.monotonic() - started) + wait
            else:
                self._panel_stale = True        # it gets this frame when the back-off ends
        self.refreshes += 1
        self.last_reason = reason
        self._last_refresh = now + (time.monotonic() - started)   # when it ended
        self._shown_sigs = sigs if sigs is not None else self.signatures(state)
        return image

    def _push(self, native, reason):
        """One full refresh of the panel, then deep sleep with its supply off.
        False when the panel failed (the caller schedules the retry)."""
        try:
            started = time.monotonic()
            self.epd.display(self.epd.getbuffer(native, dither="none"))
            self.epd.sleep()
            self._panel_failures = 0
            self._panel_retry_at = 0.0
            self._panel_stale = False
            self.panel_error = None
            logger.info(f"PhotoPainter refreshed ({reason}, {self.page}, "
                        f"{time.monotonic() - started:.1f}s)")
            return True
        except Exception as exc:
            self._panel_failures += 1
            self._panel_stale = True
            self.panel_error = str(exc) or exc.__class__.__name__
            wait = PANEL_RETRY_S[min(self._panel_failures, len(PANEL_RETRY_S)) - 1]
            logger.error(f"PhotoPainter refresh failed ({self.panel_error}); "
                         f"next try in {wait}s")
            try:
                self.epd.module_exit()
            except Exception:
                pass
            return False

    @staticmethod
    def to_native(image, rotation):
        """Upright frame -> the panel's landscape orientation. rotation 90
        means the frame stands turned 90 degrees clockwise (portrait)."""
        if rotation == 180:
            return image.rotate(180)
        if rotation == 90:
            return image.rotate(90, expand=True)
        if rotation == 270:
            return image.rotate(270, expand=True)
        return image

    def write_preview(self, image):
        webdir = getattr(self.sd, "webdir", None)
        if not webdir:
            return
        path = os.path.join(webdir, "screen.png")
        tmp = path + ".tmp"
        try:
            with open(tmp, "wb") as f:
                # in the colours the paper shows, not the glaring pure RGB inks
                ink.preview_image(image).save(f, format="PNG")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as exc:
            logger.debug(f"PhotoPainter: preview not written: {exc}")
            try:
                os.unlink(tmp)
            except OSError:
                pass

    # ── rendering ────────────────────────────────────────────────────────────

    def font(self, kind, size):
        key = (kind, int(size))
        font = self._fonts.get(key)
        if font is None:
            try:
                font = ImageFont.truetype(os.path.join(self.fontdir, FONT_FILES[kind]), int(size))
            except Exception:
                try:
                    font = ImageFont.load_default(size=int(size))
                except TypeError:  # Pillow < 10.1
                    font = ImageFont.load_default()
            self._fonts[key] = font
        return font

    def fit_font(self, kind, text, max_w, size, minimum=10):
        while size > minimum and self.font(kind, size).getlength(text) > max_w:
            size -= 1
        return self.font(kind, size)

    def icon(self, name, size):
        """A Ragnar status icon as a 1-bit mask, scaled by a whole factor."""
        key = (name, size)
        if key in self._icons:
            return self._icons[key]
        mask = None
        path = os.path.join(self.staticpicdir, name + ".bmp")
        try:
            src = ink.to_rgb(Image.open(path)).convert("L")
            factor = max(1, size // max(src.size))
            src = src.resize((src.width * factor, src.height * factor),
                             getattr(Image, "Resampling", Image).NEAREST)
            mask = src.point(lambda p: 255 if p < 128 else 0).convert("1")
        except Exception as exc:
            logger.debug(f"PhotoPainter: icon {name} unavailable: {exc}")
        self._icons[key] = mask
        return mask

    def sprite(self, frame, max_w, max_h):
        """The character frame in colour, dithered to the six inks, scaled to
        fit max_w x max_h. Cached per frame and size."""
        if frame is None:
            return None
        key = (id(frame), max_w, max_h)
        hit = self._sprites.get(key)
        if hit is not None and hit[0] is frame:
            return hit[1]
        src = None
        try:
            if hasattr(self.sd, "color_sprite"):
                src = self.sd.color_sprite(frame)
        except Exception:
            src = None
        if src is None:
            src = frame
        rgb = ink.to_rgb(src)
        scale = min(max_w / rgb.width, max_h / rgb.height)
        size = (max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale)))
        resample = getattr(Image, "Resampling", Image).LANCZOS
        big = rgb.resize(size, resample)
        out = ink.indices_to_rgb(ink.quantize_indices(big, "ordered"))
        if len(self._sprites) > 48:
            self._sprites.clear()
        self._sprites[key] = (frame, out)
        return out

    def render(self, state):
        """The upright frame for `state` (800x480, or 480x800 when rotated 90/270)."""
        self.overflow = []
        rotation = state.get("rotation", 0)
        w, h = (480, 800) if rotation in (90, 270) else (800, 480)
        image = Image.new("RGB", (w, h), WHITE)
        draw = ImageDraw.Draw(image)
        draw.fontmode = "1"                   # no anti-aliasing: six inks only
        header_h = self.draw_header(image, draw, state, w)
        footer_y = self.draw_footer(draw, state, w, h)
        box = (12, header_h + 10, w - 12, footer_y - 10)
        mode, page = state.get("mode"), state.get("page", PAGE_DASHBOARD)
        try:
            if mode == MODE_NETDIAG:
                self.draw_netdiag(image, draw, state, box)
            elif mode == MODE_WARDRIVING and page == PAGE_DASHBOARD:
                self.draw_wardriving(image, draw, state, box)
            elif page == PAGE_NETWORK:
                self.draw_network(image, draw, state, box)
            elif page == PAGE_SYSTEM:
                self.draw_system(image, draw, state, box)
            else:
                self.draw_dashboard(image, draw, state, box)
        except Exception as exc:
            logger.error(f"PhotoPainter: drawing {mode or page} failed: {exc}")
            draw.rectangle(box, fill=WHITE)
            self.message(draw, box, "Could not draw this screen", str(exc)[:120], RED)
        return image

    # -- chrome -------------------------------------------------------------------

    def chip(self, draw, x, cy, text, font, fill, fg=None, outline=None, pad=8, align="left"):
        """A rounded label. Returns the x of its far edge (right edge for
        align='left', left edge for align='right')."""
        tw = font.getlength(text)
        bw = int(tw + 2 * pad)
        bh = int(font.size * 1.25) + 4
        x0 = x if align == "left" else x - bw
        y0 = cy - bh // 2
        draw.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=bh // 2,
                               fill=fill, outline=outline, width=2 if outline else 0)
        draw.text((x0 + bw / 2, cy), text, font=font,
                  fill=fg if fg is not None else ink_on(fill if fill else WHITE), anchor="mm")
        return x0 + bw if align == "left" else x0

    def draw_header(self, image, draw, state, w):
        hh = 58
        draw.rectangle((0, 0, w - 1, hh - 1), fill=BLACK)
        title = state.get("title") or "RAGNAR"
        tfont = self.fit_font("title", title, 230 if w >= 800 else 150, 44 if w >= 800 else 38, 22)
        draw.text((14, hh // 2 + 2), title, font=tfont, fill=YELLOW, anchor="lm")
        x = 14 + int(tfont.getlength(title)) + 12
        small = self.font("bold", 15)
        x = self.chip(draw, x, hh // 2, "MANUAL" if state.get("manual") else "AUTO", small,
                      fill=None, fg=WHITE, outline=WHITE, pad=7) + 10
        rx = w - 12
        bat = state.get("battery")
        if bat:
            rx = self.draw_battery(draw, rx, hh // 2, bat) - 14
        for label, on in (("USB", state.get("usb")), ("PAN", state.get("pan")), ("BT", state.get("bt"))):
            if on and rx - x > 200:
                rx = self.chip(draw, rx, hh // 2, label, small, fill=BLUE, fg=WHITE, pad=6,
                               align="right") - 8
        self.draw_wifi(draw, x, rx, hh // 2, state)
        return hh

    def chip_that_fits(self, draw, left, right, cy, font, fill, texts, pad=8):
        """The first of `texts` whose chip fits between left and right,
        right-aligned; nothing when none does."""
        for text in texts:
            if font.getlength(text) + 2 * pad + 6 <= right - left:
                self.chip(draw, right, cy, text, font, fill=fill, pad=pad, align="right")
                return True
        return False

    def draw_battery(self, draw, right, cy, bat):
        level = bat.get("level", 0)
        colour = GREEN if level >= 40 else (YELLOW if level >= 20 else RED)
        bw, bh = 40, 20
        x1 = right - 4
        x0 = x1 - bw
        y0, y1 = cy - bh // 2, cy + bh // 2
        draw.rectangle((x1, cy - 5, x1 + 4, cy + 5), fill=WHITE)              # nub
        draw.rectangle((x0, y0, x1, y1), outline=WHITE, width=2)
        inner = int((bw - 6) * level / 100)
        if inner > 0:
            draw.rectangle((x0 + 3, y0 + 3, x0 + 3 + inner, y1 - 3), fill=colour)
        text = f"{level}%"
        font = self.font("bold", 20)
        tx = x0 - 8
        draw.text((tx, cy), text, font=font, fill=WHITE if colour != RED else RED, anchor="rm")
        tx -= int(font.getlength(text)) + 6
        if bat.get("charging"):
            # a lightning bolt
            bx, by = tx - 12, cy
            draw.polygon([(bx + 7, by - 11), (bx, by + 2), (bx + 5, by + 2), (bx + 3, by + 11),
                          (bx + 11, by - 2), (bx + 6, by - 2)], fill=YELLOW)
            tx = bx - 4
        return tx

    def draw_wifi(self, draw, left, right, cy, state):
        """Wi-Fi / AP status between the title and the right-hand items."""
        font = self.font("regular", 19)
        small = self.font("bold", 15)
        if state.get("ap"):
            clients = state.get("ap_clients", 0)
            self.chip_that_fits(draw, left, right, cy, small, YELLOW,
                                (f"AP  {clients} client{'s' if clients != 1 else ''}", "AP"))
            return
        if not state.get("wifi"):
            # While wardriving the radio is busy scanning, so no link is normal.
            if state.get("mode") != MODE_WARDRIVING:
                self.chip_that_fits(draw, left, right, cy, small, RED, ("Wi-Fi offline", "Offline"))
            return
        ssid = state.get("wifi_text", "")
        if ssid.lower().startswith("wifi:"):
            ssid = ssid.split(":", 1)[1].strip()
        if ssid.lower() in ("connected", "disconnected", "unknown", "cycling"):
            ssid = ""
        bars_w = 26
        x_bars = right - bars_w
        quality = state.get("quality")
        level = 4 if quality is None else sum(1 for t in (8, 28, 52, 70) if quality >= t)
        for i in range(4):
            bh = 6 + i * 4
            bx = x_bars + i * 7
            box = (bx, cy + 10 - bh, bx + 4, cy + 10)
            if i < level:
                draw.rectangle(box, fill=WHITE)
            else:
                draw.rectangle(box, outline=WHITE, width=1)
        avail = x_bars - 10 - left
        text = ellipsize(font, ssid, avail) if ssid else ""
        # A stub like "Ho..." says nothing; the bars alone read better.
        if text and (text == ssid or len(text) >= 9):
            draw.text((x_bars - 10, cy), text, font=font, fill=WHITE, anchor="rm")

    def draw_footer(self, draw, state, w, h):
        fy = h - 40
        draw.line((12, fy, w - 12, fy), fill=BLACK, width=2)
        font = self.font("regular", 17)
        mono = self.font("mono", 17)
        cy = fy + 20
        ip = state.get("ip")
        left = f"{ip}:{WEB_PORT}" if ip else "no network address"
        draw.text((14, cy), left, font=mono, fill=BLUE if ip else RED, anchor="lm")
        x = 14 + mono.getlength(left)
        now = state.get("now") or datetime.now()
        mode = state.get("mode")
        if mode == MODE_NETDIAG:
            where = "Network diagnostics"          # one screen, the keys do not page it
        else:
            where = "Wardriving" if (mode == MODE_WARDRIVING and state.get("page") == PAGE_DASHBOARD) \
                else PAGE_TITLES.get(state.get("page"), "")
            where += f" {state.get('page_index', 1)}/{state.get('page_count', len(PAGES))}"
        right = f"{where}   Updated {now:%H:%M}"
        draw.text((w - 14, cy), right, font=font, fill=BLACK, anchor="rm")
        panel = state.get("panel") or {}
        if panel.get("error"):
            room = w - 14 - font.getlength(right) - 16 - (x + 16)
            if room > 60:
                draw.text((x + 16, cy), ellipsize(font, "Panel: " + panel["error"], room),
                          font=font, fill=RED, anchor="lm")
        return fy

    def message(self, draw, box, title, detail=None, colour=BLACK):
        cx = (box[0] + box[2]) // 2
        cy = (box[1] + box[3]) // 2
        tf = self.font("bold", 30)
        draw.text((cx, cy - 18), title, font=tf, fill=colour, anchor="mm")
        if detail:
            df = self.font("regular", 20)
            lines, _ = wrap_text(df, detail, box[2] - box[0] - 40, 3)
            for i, line in enumerate(lines):
                draw.text((cx, cy + 22 + i * 26), line, font=df, fill=BLACK, anchor="mm")

    def section_title(self, draw, x, y, text, colour=BLACK, size=22, right=None, note=None):
        """A heading in the section's colour over a rule of the same colour
        (when `right` is given). Returns the y where the content starts."""
        font = self.font("bold", size)
        draw.text((x, y), text, font=font, fill=colour, anchor="lt")
        if note and right is not None:
            nf = self.font("regular", 17)
            draw.text((right, y + 3), note, font=nf, fill=BLACK, anchor="rt")
        if right is None:
            return y + int(size * 1.35)
        rule_y = y + int(size * 1.2)
        draw.line((x, rule_y, right, rule_y), fill=colour, width=2)
        return rule_y + 6

    # -- dashboard ------------------------------------------------------------------

    def draw_dashboard(self, image, draw, state, box):
        x0, y0, x1, y1 = box
        if (x1 - x0) < 600:
            # portrait: the character on top, what he says, then the counters
            self.draw_character(image, draw, state, (x0 + 50, y0, x1 - 50, y0 + 250))
            self.draw_bubble(draw, (x0, y0 + 290, x1, y1 - 242), state.get("says", ""), tail="up")
            self.draw_tiles(image, draw, state, (x0, y1 - 226, x1, y1), cols=5)
        else:
            self.draw_character(image, draw, state, (x0, y0, x0 + 268, y1))
            self.draw_tiles(image, draw, state, (x0 + 284, y0, x1, y0 + 226), cols=5)
            self.draw_bubble(draw, (x0 + 284, y0 + 238, x1, y1), state.get("says", ""), tail="left")

    def draw_character(self, image, draw, state, box):
        x0, y0, x1, y1 = box
        label, colour = describe_status(state.get("status"))
        chip_font = self.fit_font("bold", label, (x1 - x0) - 24, 20, 13)
        chip_h = int(chip_font.size * 1.25) + 4
        sprite_h = (y1 - y0) - chip_h - 14
        sprite = self.sprite(state.get("frame"), x1 - x0, sprite_h)
        if sprite is not None:
            sx = x0 + ((x1 - x0) - sprite.width) // 2
            sy = y0 + max(0, (sprite_h - sprite.height) // 2)
            image.paste(sprite, (sx, sy))
        else:
            self.message(draw, (x0, y0, x1, y0 + sprite_h), "RAGNAR", None)
        cx = (x0 + x1) // 2
        cy = y1 - chip_h // 2
        tw = chip_font.getlength(label)
        self.chip(draw, int(cx - tw / 2 - 12), cy, label, chip_font, fill=colour, pad=12)

    def draw_tiles(self, image, draw, state, box, cols=5):
        """The ten counters as cards: label, Ragnar's icon, number. The cards
        for findings (vulnerabilities, credentials, zombies) fill with their
        colour once there is something to report."""
        x0, y0, x1, y1 = box
        rows = (len(STAT_TILES) + cols - 1) // cols
        gap = 8
        tw = ((x1 - x0) - gap * (cols - 1)) // cols
        th = ((y1 - y0) - gap * (rows - 1)) // rows
        counts = state.get("counts", {})
        label_font = self.font("bold", 15)
        for i, (key, label, icon_name, colour, hot_when_set) in enumerate(STAT_TILES):
            r, c = divmod(i, cols)
            tx = x0 + c * (tw + gap)
            ty = y0 + r * (th + gap)
            value = counts.get(key, 0)
            if (hot_when_set and value > 0) or colour == YELLOW:
                draw.rounded_rectangle((tx, ty, tx + tw, ty + th), radius=10, fill=colour)
                fg = icon_ink = ink_on(colour)
            else:
                draw.rounded_rectangle((tx, ty, tx + tw, ty + th), radius=10, outline=BLACK, width=2)
                draw.rounded_rectangle((tx, ty, tx + tw, ty + 9), radius=4, fill=colour)
                fg, icon_ink = BLACK, colour
            draw.text((tx + tw // 2, ty + 14), ellipsize(label_font, label, tw - 8),
                      font=label_font, fill=fg, anchor="mt")
            mask = self.icon(icon_name, 36)
            if mask is not None:
                draw.bitmap((tx + (tw - mask.width) // 2, ty + 34), mask, fill=icon_ink)
            text = fmt_count(value)
            num_font = self.fit_font("bold", text, tw - 12, 32, 16)
            draw.text((tx + tw // 2, ty + th - 8), text, font=num_font, fill=fg, anchor="ms")

    def draw_bubble(self, draw, box, text, tail="left"):
        x0, y0, x1, y1 = box
        draw.rounded_rectangle(box, radius=18, fill=WHITE, outline=BLACK, width=3)
        if tail == "left":
            ty = y0 + 46
            draw.polygon([(x0 + 2, ty - 12), (x0 - 16, ty + 2), (x0 + 2, ty + 14)], fill=WHITE)
            draw.line([(x0 + 1, ty - 12), (x0 - 16, ty + 2), (x0 + 1, ty + 14)], fill=BLACK, width=3)
        elif tail == "up":
            tx = (x0 + x1) // 2
            draw.polygon([(tx - 14, y0 + 2), (tx, y0 - 16), (tx + 14, y0 + 2)], fill=WHITE)
            draw.line([(tx - 14, y0 + 1), (tx, y0 - 16), (tx + 14, y0 + 1)], fill=BLACK, width=3)
        pad = 18
        inner_w = (x1 - x0) - 2 * pad
        inner_h = (y1 - y0) - 2 * pad
        text = (text or "...").strip()
        for size in (28, 26, 24, 22, 20, 18):
            font = self.font("fun", size)
            line_h = int(size * 1.22)
            max_lines = max(1, inner_h // line_h)
            lines, fitted = wrap_text(font, text, inner_w, max_lines)
            if fitted:
                break
        block_h = len(lines) * line_h
        y = y0 + pad + max(0, (inner_h - block_h) // 2)
        for line in lines:
            draw.text((x0 + pad, y), line, font=font, fill=BLACK, anchor="la")
            y += line_h

    # -- network page -----------------------------------------------------------------

    def draw_network(self, image, draw, state, box):
        x0, y0, x1, y1 = box
        portrait = (x1 - x0) < 600
        if portrait:
            hosts_box = (x0, y0, x1, y1 - 386)
            loot_box = (x0, y1 - 368, x1, y1)
        else:
            hosts_box = (x0, y0, x0 + 462, y1)
            loot_box = (x0 + 480, y0, x1, y1)
        self.draw_hosts(draw, state.get("hosts") or [], state.get("counts", {}), hosts_box)
        draw.line(((loot_box[0] - 10, loot_box[1]), (loot_box[0] - 10, loot_box[3]))
                  if not portrait else ((x0, loot_box[1] - 8), (x1, loot_box[1] - 8)),
                  fill=BLACK, width=2)
        self.draw_loot(draw, state.get("loot") or {}, state.get("counts", {}), loot_box)

    def draw_hosts(self, draw, hosts, counts, box):
        x0, y0, x1, y1 = box
        alive = sum(1 for h in hosts if h["status"] == "alive")
        total = len(hosts) or counts.get("networkkbnbr", 0)
        y = self.section_title(draw, x0, y0, "Hosts", BLUE, right=x1,
                               note=f"{alive} alive / {total} known")
        if not hosts:
            self.message(draw, (x0, y, x1, y1), "No hosts yet", "Ragnar lists hosts here once a "
                         "network scan has run.", BLACK)
            return
        mono = self.font("mono", 18)
        name_font = self.font("regular", 17)
        bold = self.font("bold", 18)
        row_h = 26
        rows = max(0, (y1 - y) // row_h)
        shown = hosts[:rows]
        if len(hosts) > rows and rows > 0:
            shown = hosts[:rows - 1]
        ip_w = mono.getlength("255.255.255.255") + 10
        for h in shown:
            cy = y + row_h // 2
            dot = GREEN if h["status"] == "alive" else (YELLOW if h["status"] == "degraded" else WHITE)
            draw.ellipse((x0 + 2, cy - 6, x0 + 14, cy + 6), fill=dot, outline=BLACK)
            draw.text((x0 + 22, cy), h["ip"], font=mono, fill=BLACK, anchor="lm")
            ports = f"{h['ports']} port{'s' if h['ports'] != 1 else ''}" if h["ports"] else "-"
            draw.text((x1, cy), ports, font=bold, fill=BLUE if h["ports"] else BLACK, anchor="rm")
            right_edge = x1 - bold.getlength("999 ports") - 10
            nx = x0 + 22 + ip_w
            if h["vulns"]:
                self.chip(draw, int(right_edge), cy, "VULN", self.font("bold", 13), fill=RED,
                          pad=5, align="right")
                right_edge -= 52
            if h["name"] and right_edge - nx > 30:
                draw.text((nx, cy), ellipsize(name_font, h["name"], right_edge - nx), font=name_font,
                          fill=BLACK, anchor="lm")
            y += row_h
        if len(shown) < len(hosts):
            draw.text((x0 + 22, y + row_h // 2), f"+ {len(hosts) - len(shown)} more",
                      font=name_font, fill=BLACK, anchor="lm")

    def draw_loot(self, draw, loot, counts, box):
        x0, y0, x1, y1 = box
        creds = loot.get("creds") or {}
        total = sum(int(v or 0) for v in creds.values()) if creds else counts.get("crednbr", 0)
        y = self.section_title(draw, x0, y0, "Credentials", GREEN, right=x1, note=f"{total} total")
        bold = self.font("bold", 17)
        label_w = 74
        top = max([int(creds.get(name, 0) or 0) for name, _ in CRED_SERVICES] + [1])
        for name, _attr in CRED_SERVICES:
            n = int(creds.get(name, 0) or 0)
            cy = y + 13
            draw.text((x0, cy), name, font=bold, fill=BLACK, anchor="lm")
            bx0, bx1 = x0 + label_w, x1 - 52
            draw.rectangle((bx0, cy - 8, bx1, cy + 8), outline=BLACK, width=1)
            if n:
                draw.rectangle((bx0, cy - 8, bx0 + max(4, int((bx1 - bx0) * n / top)), cy + 8),
                               fill=GREEN, outline=BLACK)
            draw.text((x1, cy), fmt_count(n), font=bold, fill=BLACK, anchor="rm")
            y += 26
        y = self.section_title(draw, x0, y + 8, "Findings", RED, right=x1)
        rows = (
            ("Vulnerabilities", counts.get("vulnnbr", 0), RED),
            ("Vuln scan reports", loot.get("vuln_reports"), RED),
            ("Hosts scanned", loot.get("vuln_hosts"), BLUE),
            ("Files looted", loot.get("loot_files", counts.get("datanbr", 0)), GREEN),
            ("Zombies", counts.get("zombiesnbr", 0), RED),
        )
        font = self.font("regular", 18)
        pill = self.font("bold", 16)
        for i, (label, value, colour) in enumerate(rows):
            if y + 26 > y1:
                self.overflow.append(("Findings", len(rows) - i))
                break
            cy = y + 13
            shown = "-" if value is None else fmt_count(value)
            draw.text((x0, cy), label, font=font, fill=BLACK, anchor="lm")
            if isinstance(value, (int, float)) and value > 0:
                self.chip(draw, x1, cy, shown, pill, fill=colour, pad=8, align="right")
            else:
                draw.text((x1, cy), shown, font=bold, fill=BLACK, anchor="rm")
            y += 26

    # -- system page ----------------------------------------------------------------------

    def draw_system(self, image, draw, state, box):
        x0, y0, x1, y1 = box
        sysf = state.get("sys") or {}
        bat = state.get("battery")
        portrait = (x1 - x0) < 600
        col_w = (x1 - x0) if portrait else ((x1 - x0) - 24) // 2
        left = (x0, y0, x0 + col_w, y1)
        right = (x0 + col_w + 24, y0, x1, y1) if not portrait else (x0, y0, x1, y1)

        ip = state.get("ip")
        ssid = state.get("wifi_text", "")
        network_rows = [
            ("Hostname", sysf.get("hostname") or "-", BLACK),
            ("Wi-Fi", ssid.split(":", 1)[1].strip() if ":" in ssid else (ssid or "-"),
             GREEN if state.get("wifi") else RED),
        ]
        if state.get("quality") is not None:
            network_rows.append(("Signal", f"{int(state['quality'])}%", BLACK))
        network_rows += [
            ("Address", ip or "none", BLUE if ip else RED),
            ("Web UI", f"http://{ip}:{WEB_PORT}" if ip else "-", BLUE),
        ]
        if state.get("ap"):
            network_rows.append(("Access point", f"on, {state.get('ap_clients', 0)} clients", YELLOW))

        if bat:
            state_text = ("charging" if bat.get("charging") else "on battery") \
                if bat.get("charging") is not None else "-"
            power_rows = [("Battery", f"{bat['level']}%",
                           GREEN if bat["level"] >= 40 else (BLACK if bat["level"] >= 20 else RED)),
                          ("State", state_text, BLACK)]
            if bat.get("voltage") is not None:
                power_rows.append(("Voltage", f"{bat['voltage']:.2f} V", BLACK))
            if bat.get("current_ma") is not None:
                power_rows.append(("Current", f"{bat['current_ma']:+.0f} mA", BLACK))
        else:
            power_rows = [("Battery", "no monitor found", BLACK)]

        device_rows = []
        if "cpu_temp" in sysf:
            t = sysf["cpu_temp"]
            device_rows.append(("CPU temp", f"{t:.0f} °C", RED if t >= 75 else BLACK))
        if "load" in sysf:
            device_rows.append(("Load", f"{sysf['load']:.2f}", BLACK))
        if "mem_used_pct" in sysf:
            device_rows.append(("Memory", f"{sysf['mem_used_pct']:.0f}% used", BLACK))
        if "disk_used_pct" in sysf:
            device_rows.append(("Disk", f"{sysf['disk_used_pct']:.0f}% used, "
                                        f"{sysf.get('disk_free_gb', 0):.1f} GB free",
                                RED if sysf["disk_used_pct"] >= 90 else BLACK))
        if "uptime" in sysf:
            device_rows.append(("Uptime", fmt_duration(sysf["uptime"]), BLACK))

        policy = state.get("policy") or RefreshPolicy()
        panel = state.get("panel") or {}
        keys = state.get("keys")
        last = panel.get("last_s")
        ragnar_rows = [
            ("Version", state.get("version") or "-", BLACK),
            ("Mode", "Manual" if state.get("manual") else "Automatic", BLACK),
            ("Panel", ("refreshed {} times".format(panel.get("refreshes", 0))
                       + (f", {last:.0f} s each" if last else ""))
             if panel.get("present") else "not found (web preview only)",
             BLACK if panel.get("present") else RED),
            ("Refresh", f"every {fmt_duration(policy.interval)} when changed", BLACK),
        ]
        if state.get("quiet"):
            ragnar_rows.append(("Quiet hours", state["quiet"], BLACK))
        ragnar_rows.append(("Keys", "KEY1 refresh, KEY2 next" if keys else "off", BLACK))

        if portrait:
            y = self.draw_rows(draw, left, y0, "Network", BLUE, network_rows, row_h=24)
            y = self.draw_rows(draw, left, y + 12, "Power", GREEN, power_rows, row_h=24)
            y = self.draw_rows(draw, left, y + 12, "Device", BLACK, device_rows, row_h=24)
            self.draw_rows(draw, left, y + 12, "Ragnar", RED, ragnar_rows, row_h=24)
        else:
            y = self.draw_rows(draw, left, y0, "Network", BLUE, network_rows)
            y = self.draw_rows(draw, left, y + 12, "Power", GREEN, power_rows)
            if bat and y + 40 <= y1:
                self.draw_gauge(draw, left[0], y + 10, left[2], bat["level"])
            y = self.draw_rows(draw, right, y0, "Device", BLACK, device_rows)
            self.draw_rows(draw, right, y + 12, "Ragnar", RED, ragnar_rows)

    def draw_gauge(self, draw, x0, y, x1, level):
        """A battery-shaped bar filled to `level` percent."""
        colour = GREEN if level >= 40 else (YELLOW if level >= 20 else RED)
        h = 26
        body = x1 - 10
        draw.rounded_rectangle((x0, y, body, y + h), radius=6, outline=BLACK, width=2)
        draw.rectangle((body, y + 8, x1 - 4, y + h - 8), fill=BLACK)
        inner = int((body - x0 - 10) * max(0, min(100, level)) / 100)
        if inner > 0:
            draw.rectangle((x0 + 5, y + 5, x0 + 5 + inner, y + h - 5), fill=colour)

    def draw_rows(self, draw, box, y, title, colour, rows, row_h=25, label_w=118):
        """A titled block of label/value rows. Rows that do not fit are left
        out and noted in self.overflow (the layouts are sized so this never
        happens with real data; the tests check it)."""
        x0, _y0, x1, y1 = box
        if y + 32 + row_h > y1:
            self.overflow.append((title, len(rows)))
            return y
        y = self.section_title(draw, x0, y, title, colour, size=21, right=x1)
        label_font = self.font("regular", 18)
        value_font = self.font("bold", 18)
        for i, (label, value, vcolour) in enumerate(rows):
            if y + row_h > y1:
                self.overflow.append((title, len(rows) - i))
                break
            cy = y + row_h // 2
            draw.text((x0, cy), label, font=label_font, fill=BLACK, anchor="lm")
            draw.text((x0 + label_w, cy), ellipsize(value_font, value, x1 - x0 - label_w),
                      font=value_font, fill=vcolour, anchor="lm")
            y += row_h
        return y

    # -- wardriving -----------------------------------------------------------------------

    def draw_wardriving(self, image, draw, state, box):
        x0, y0, x1, y1 = box
        wd = (state.get("wd") or {})
        st = wd.get("status") or {}
        if not st.get("running"):
            starting = st.get("starting") or not st.get("session_id")
            self.message(draw, box, "Wardriving starting..." if starting else "Wardriving stopped",
                         "Waiting for the engine" if starting else "Start it from the web UI",
                         BLUE if starting else BLACK)
            return
        stats = st.get("stats") or {}
        gps = st.get("gps") or {}
        portrait = (x1 - x0) < 600
        if portrait:
            left = (x0, y0, x1, y0 + 300)
            map_box = (x0, y0 + 312, x1, y1)
        else:
            left = (x0, y0, x0 + 300, y1)
            map_box = (x0 + 316, y0, x1, y1)

        lx0, ly0, lx1, ly1 = left
        y = self.section_title(draw, lx0, ly0, "Wardriving", BLUE, size=24, right=lx1)
        total = stats.get("total_networks", st.get("total_networks", 0)) or 0
        big = self.fit_font("bold", fmt_count(total), lx1 - lx0, 64, 30)
        draw.text((lx0, y), fmt_count(total), font=big, fill=BLACK, anchor="lt")
        nf = self.font("regular", 18)
        draw.text((lx0 + big.getlength(fmt_count(total)) + 10, y + big.size - 8), "networks",
                  font=nf, fill=BLACK, anchor="ls")
        y += big.size + 12
        rows = [
            ("2.4 GHz", stats.get("band_2_4ghz", 0), YELLOW),
            ("5 GHz", stats.get("band_5ghz", 0), BLUE),
        ]
        if stats.get("band_6ghz"):
            rows.append(("6 GHz", stats.get("band_6ghz", 0), RED))
        rows += [
            ("Open / WEP", f"{stats.get('open_networks', 0)} / {stats.get('wep_networks', 0)}", RED),
            ("Bluetooth", stats.get("bluetooth_devices", st.get("bluetooth_count", 0)), BLUE),
        ]
        for label, key_count in (("Zigbee", "zigbee_devices"), ("Cell towers", "cell_towers"),
                                 ("Cameras", "cameras")):
            if stats.get(key_count):
                rows.append((label, stats.get(key_count), BLACK))
        bold = self.font("bold", 19)
        for label, value, colour in rows:
            if y + 26 > ly1 - 56:
                break
            draw.rectangle((lx0, y + 5, lx0 + 12, y + 17), fill=colour, outline=BLACK)
            draw.text((lx0 + 20, y + 11), label, font=nf, fill=BLACK, anchor="lm")
            draw.text((lx1, y + 11), value if isinstance(value, str) else fmt_count(value),
                      font=bold, fill=BLACK, anchor="rm")
            y += 27
        if gps.get("has_fix"):
            gps_text = f"GPS {gps.get('latitude', 0):.4f}, {gps.get('longitude', 0):.4f}"
            gps_colour = GREEN
        elif gps.get("connected"):
            seen = gps.get("satellites_in_view")
            gps_text = f"GPS searching ({int(seen)} in view)" if isinstance(seen, (int, float)) and seen \
                else "GPS searching..."
            gps_colour = YELLOW
        else:
            gps_text, gps_colour = "No GPS", RED
        gf = self.fit_font("bold", gps_text, lx1 - lx0 - 16, 18, 12)
        self.chip(draw, lx0, ly1 - 18, gps_text, gf, fill=gps_colour, pad=8)
        self.draw_map(draw, map_box, wd.get("track") or [], wd.get("nets") or [], wd.get("here"))

    def draw_map(self, draw, box, track, nets, here):
        x0, y0, x1, y1 = box
        draw.rectangle(box, outline=BLACK, width=2)
        pts = list(track) + list(nets) + ([here] if here else [])
        pts = [p for p in pts if p and p[0] is not None and p[1] is not None]
        if not pts:
            self.message(draw, box, "Waiting for a GPS fix", "The track and located networks "
                         "appear here.", BLACK)
            return
        import math
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        min_lat, max_lat, min_lon, max_lon = min(lats), max(lats), min(lons), max(lons)
        lon_scale = math.cos(math.radians((min_lat + max_lat) / 2.0)) or 1.0
        d_lat = max(max_lat - min_lat, 1e-5)
        d_lon = max((max_lon - min_lon) * lon_scale, 1e-5)
        pad = 16
        scale = min((x1 - x0 - 2 * pad) / d_lon, (y1 - y0 - 2 * pad) / d_lat)
        ox = x0 + pad + ((x1 - x0 - 2 * pad) - d_lon * scale) / 2.0
        oy = y0 + pad + ((y1 - y0 - 2 * pad) - d_lat * scale) / 2.0

        def xy(lat, lon):
            return int(ox + (lon - min_lon) * lon_scale * scale), int(oy + (max_lat - lat) * scale)

        for lat, lon in nets:
            px, py = xy(lat, lon)
            draw.rectangle((px - 1, py - 1, px + 1, py + 1), fill=BLACK)
        line = [xy(p[0], p[1]) for p in track if p and p[0] is not None]
        if len(line) > 1:
            draw.line(line, fill=BLUE, width=3)
        if here:
            px, py = xy(here[0], here[1])
            draw.ellipse((px - 9, py - 9, px + 9, py + 9), outline=RED, width=3)
            draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=RED)
        font = self.font("regular", 15)
        draw.text((x1 - 8, y0 + 8), f"{len(nets)} located  {len(track)} track points", font=font,
                  fill=BLACK, anchor="rt")

    # -- network diagnostic mode ------------------------------------------------------------

    def draw_netdiag(self, image, draw, state, box):
        x0, y0, x1, y1 = box
        nd = state.get("netdiag") or {}
        data = nd.get("data") or {}
        wifi = nd.get("wifi") or {}
        eth = data.get("eth") or {}
        gw = data.get("gateway") or {}
        dns = data.get("dns") or []
        lldp = data.get("lldp") or {}
        neighbor = lldp.get("neighbor") or {}

        if eth:
            link_up = eth.get("link_detected")
            link = "UP" if link_up is True else ("DOWN" if link_up is False
                                                 else str(eth.get("operstate", "?")).upper())
            link_rows = [("Interface", eth.get("name") or "-", BLACK),
                         ("Link", link, GREEN if link == "UP" else RED),
                         ("Speed", eth.get("speed") or "-", BLACK),
                         ("Duplex", eth.get("duplex") or "-", BLACK),
                         ("MAC", eth.get("mac") or "-", BLACK)]
        else:
            link_rows = [("Ethernet", "not found", RED),
                         ("Ports seen", str(data.get("eth_count", 0)), BLACK)]
        ipv4 = (eth.get("ipv4") if eth else None) or []
        ip_rows = [("Method", (eth.get("ip_method") if eth else None) or "-", BLACK),
                   ("IPv4", ipv4[0] if ipv4 else "none", BLUE if ipv4 else RED),
                   ("Gateway", gw.get("ip") or "-", BLACK)]
        if gw.get("ptr"):
            ip_rows.append(("GW name", gw["ptr"], BLACK))
        ip_rows += [("DNS", ", ".join(dns[:2]) if dns else "-", BLACK)]
        if not lldp.get("installed", True):
            sw_rows = [("LLDP", "not installed", RED)]
        elif not neighbor:
            sw_rows = [("Switch", "none seen yet", BLACK), ("Note", "LLDP announces every ~30 s", BLACK)]
        else:
            sw_rows = [("Switch", neighbor.get("switch_name") or "-", BLACK),
                       ("Port", neighbor.get("port_descr") or neighbor.get("port_id") or "-", BLUE),
                       ("VLAN", str(neighbor.get("vlan_id") or "-"), BLACK),
                       ("Protocol", neighbor.get("protocol") or "-", BLACK),
                       ("Mgmt IP", neighbor.get("mgmt_ip") or "-", BLACK)]
        if wifi.get("ssid"):
            wifi_rows = [("SSID", wifi["ssid"], GREEN)]
            if wifi.get("signal") is not None:
                wifi_rows.append(("RSSI", f"{wifi['signal']} dBm, {wifi.get('quality', '?')}%", BLACK))
            if wifi.get("band"):
                wifi_rows.append(("Band", f"{wifi['band']} GHz ch {wifi.get('channel', '?')}", BLACK))
            if wifi.get("rate"):
                wifi_rows.append(("Rate", f"{int(wifi['rate'])} Mbps", BLACK))
        else:
            wifi_rows = [("Wi-Fi", "not connected", RED)]

        portrait = (x1 - x0) < 600
        if portrait:
            h4 = (y1 - y0 - 24) // 4
            cards = [(x0, y0 + i * (h4 + 8), x1, y0 + i * (h4 + 8) + h4) for i in range(4)]
        else:
            cw = (x1 - x0 - 16) // 2
            ch = (y1 - y0 - 16) // 2
            cards = [(x0, y0, x0 + cw, y0 + ch), (x0 + cw + 16, y0, x1, y0 + ch),
                     (x0, y0 + ch + 16, x0 + cw, y1), (x0 + cw + 16, y0 + ch + 16, x1, y1)]
        for card, (title, colour, rows) in zip(cards, (("Link", BLUE, link_rows),
                                                       ("Addressing", BLUE, ip_rows),
                                                       ("Switch port", BLACK, sw_rows),
                                                       ("Wi-Fi", GREEN, wifi_rows))):
            cx0, cy0, cx1, cy1 = card
            draw.rounded_rectangle(card, radius=12, outline=BLACK, width=2)
            self.draw_rows(draw, (cx0 + 12, cy0, cx1 - 12, cy1 - 4), cy0 + 8, title, colour, rows,
                           row_h=23 if portrait else 25)


def run_on(display):
    """display.py entry point."""
    PhotoPainterScreen(display).run()


# ── command line: check or clear the panel ───────────────────────────────────

INK_NAMES = ("Black", "White", "Yellow", "Red", "Blue", "Green")


def colour_test_card(width=ink.EPD_WIDTH, height=ink.EPD_HEIGHT):
    """Six labelled bars, one per ink: what a healthy panel shows."""
    image = Image.new("RGB", (width, height), WHITE)
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"                       # no anti-aliasing: six inks only
    try:
        font = ImageFont.truetype(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                               "resources", "fonts", FONT_FILES["bold"]), 30)
    except Exception:
        font = ImageFont.load_default()
    bar = width // len(ink.PALETTE)
    for i, (colour, name) in enumerate(zip(ink.PALETTE, INK_NAMES)):
        x0 = i * bar
        x1 = width if i == len(ink.PALETTE) - 1 else x0 + bar
        draw.rectangle((x0, 0, x1 - 1, height - 1), fill=colour)
        text_w = draw.textlength(name, font=font)
        draw.text((x0 + (x1 - x0 - text_w) / 2, height // 2 - 15), name, font=font,
                  fill=ink_on(colour))
    draw.rectangle((0, 0, width - 1, height - 1), outline=BLACK, width=2)
    return image


def main(argv=None):
    """Check or clear the panel by hand. Ragnar must be stopped first: it
    holds the panel's pins while it runs."""
    import argparse
    parser = argparse.ArgumentParser(
        description="Check or clear the PhotoPainter's panel. Stop Ragnar first "
                    "(sudo systemctl stop ragnar): it holds the panel's pins.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--test", action="store_true",
                        help="show six labelled colour bars (takes about 30 s)")
    action.add_argument("--clear", action="store_true",
                        help="clear the panel to white, as Waveshare advises before "
                             "storing the frame for a long time")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    epd = ink.EPD()
    try:
        if epd.init() != 0:
            print("The PhotoPainter panel could not be opened. Is SPI on "
                  "(sudo raspi-config nonint do_spi 0, then reboot) and Ragnar stopped?")
            return 1
        if args.clear:
            epd.Clear()
        else:
            epd.display(epd.getbuffer(colour_test_card()))
        epd.sleep()
        print("Done: the panel shows " + ("white." if args.clear else
              "six bars: black, white, yellow, red, blue, green."))
        return 0
    except Exception as exc:
        print(f"PhotoPainter panel error: {exc}")
        return 1
    finally:
        try:
            epd.module_exit()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
