#!/usr/bin/env python3
# scripts/photopainter_preview.py
"""
Render Ragnar's PhotoPainter screens from sample data, with no board attached.

    python3 scripts/photopainter_preview.py               # -> ./photopainter_preview/
    python3 scripts/photopainter_preview.py --out DIR
    python3 scripts/photopainter_preview.py --rotation 90 # portrait only
    python3 scripts/photopainter_preview.py --woman       # the shieldmaiden

Each screen is drawn by photopainter_display.py from made-up data and sent
through the real panel driver (epd7in3e) with the mock board; the frame buffer
is decoded back and checked against what was drawn, so the PNGs show exactly
the pixels the panel would show. They are written in colours close to how the
paper looks (--pure writes the exact ink RGB values instead), and
contact_sheet.png puts them all on one page.
"""

import argparse
import os
import sys
from datetime import datetime
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import photopainter_display as ppd  # noqa: E402
from resources.waveshare_epd import epd7in3e as ink  # noqa: E402
from resources.waveshare_epd import epdconfig_photopainter as board  # noqa: E402

STATUS_DIR = os.path.join(REPO, "resources", "images", "status")

SCENARIOS = (
    ("dashboard", "Dashboard, idle"),
    ("dashboard-attack", "Dashboard, brute-forcing with findings"),
    ("network", "Network: hosts and loot"),
    ("system", "System"),
    ("wardriving", "Wardriving"),
    ("netdiag", "Network diagnostic mode"),
    ("offline", "Wi-Fi lost, battery low"),
)

_HOSTS = (
    ("192.168.1.1", "router.lan", "alive", 4, False),
    ("192.168.1.10", "nas-01", "alive", 7, True),
    ("192.168.1.14", "printer-hp", "alive", 3, False),
    ("192.168.1.21", "raspberrypi", "alive", 2, True),
    ("192.168.1.23", "Synology Inc.", "alive", 5, False),
    ("192.168.1.30", "desktop-office", "alive", 1, False),
    ("192.168.1.31", "android-7f3c", "alive", 0, False),
    ("192.168.1.42", "ragnar", "alive", 2, False),
    ("192.168.1.50", "cam-frontdoor", "alive", 3, True),
    ("192.168.1.51", "cam-garage", "degraded", 3, False),
    ("192.168.1.60", "tv-livingroom", "alive", 2, False),
    ("192.168.1.77", "", "alive", 1, False),
    ("192.168.1.88", "old-laptop", "offline", 0, False),
    ("192.168.1.91", "Espressif Inc.", "offline", 0, False),
    ("192.168.1.99", "", "offline", 0, False),
    ("192.168.1.120", "homeassistant", "alive", 4, False),
    ("192.168.1.150", "iphone", "offline", 0, False),
)


def _counts(**overrides):
    counts = {"targetnbr": 14, "portnbr": 37, "vulnnbr": 0, "crednbr": 0, "zombiesnbr": 0,
              "datanbr": 3, "networkkbnbr": 17, "attacksnbr": 12, "coinnbr": 340,
              "levelnbr": 2}
    counts.update(overrides)
    return counts


def sample_state(name, rotation=0, frame=None):
    """The state photopainter_display.PhotoPainterScreen.render() takes, for
    one of SCENARIOS, as collect_state() would build it on a running unit."""
    state = {
        "page": ppd.PAGE_DASHBOARD, "mode": None, "title": "RAGNAR",
        "status": "IDLE", "says": "Bored... Let's hack something!",
        "wifi_text": "WiFi: HomeNet", "wifi": True, "quality": 76,
        "ap": False, "ap_clients": 0, "usb": False, "pan": False, "bt": False,
        "manual": False, "counts": _counts(),
        "battery": {"level": 82, "charging": False, "voltage": 3.96, "current_ma": -310.0,
                    "model": "PhotoPainter INA219"},
        "rotation": rotation, "wardriving": None, "frame": frame,
        "now": datetime(2026, 12, 2, 14, 37), "ip": "192.168.1.42",
        "panel": {"present": True, "error": None, "refreshes": 37, "last_s": 12.4},
    }
    if name == "dashboard-attack":
        state.update(status="SSHBruteforce",
                     says="Found a weak password on 192.168.1.21. Trying the rest of "
                          "the network before anyone notices.",
                     counts=_counts(vulnnbr=12, crednbr=3, zombiesnbr=1, datanbr=9,
                                    attacksnbr=41, coinnbr=1270, levelnbr=6),
                     battery={"level": 54, "charging": True, "voltage": 4.08,
                              "current_ma": 420.0, "model": "PhotoPainter INA219"},
                     usb=True)
    elif name == "network":
        state.update(page=ppd.PAGE_NETWORK, status="NmapVulnScanner",
                     counts=_counts(vulnnbr=12, crednbr=3, zombiesnbr=1, datanbr=9))
        state["hosts"] = [{"ip": ip, "name": n, "status": st, "ports": p, "vulns": v}
                          for ip, n, st, p, v in _HOSTS]
        state["hosts"].sort(key=lambda h: (h["status"] != "alive", -h["ports"],
                                           tuple(int(x) for x in h["ip"].split("."))))
        state["loot"] = {"creds": {"SSH": 2, "SMB": 1, "FTP": 0, "Telnet": 0, "RDP": 0, "SQL": 0},
                         "loot_files": 9, "attack_logs": 41, "vuln_reports": 6, "vuln_hosts": 5}
    elif name == "system":
        state.update(page=ppd.PAGE_SYSTEM)
        state["sys"] = {"hostname": "ragnar", "uptime": 3 * 86400 + 5 * 3600 + 12 * 60,
                        "cpu_temp": 48.3, "load": 0.62, "mem_used_pct": 61.0,
                        "mem_total_mb": 427.0, "disk_used_pct": 38.0, "disk_free_gb": 18.4}
        state["version"] = "e8feadd 2026-12-01"
        state["keys"] = {"key1": 5, "key2": 6}
        state["policy"] = ppd.RefreshPolicy()
        state["quiet"] = "23:00-07:00"
    elif name == "wardriving":
        state.update(mode=ppd.MODE_WARDRIVING, status="IDLE",
                     wifi=False, wifi_text="Wardriving", battery={
                         "level": 67, "charging": False, "voltage": 3.88, "current_ma": -540.0,
                         "model": "PhotoPainter INA219"})
        track = [(59.3293 + i * 0.0004, 18.0686 + i * 0.0007 + (0.0006 if i > 20 else 0.0))
                 for i in range(36)]
        nets = [(59.3293 + (i % 9) * 0.0016 + 0.0003 * (i % 4), 18.0686 + (i // 9) * 0.0062
                 + 0.0009 * (i % 5)) for i in range(64)]
        state["wd"] = {
            "status": {"running": True, "session_id": "s1", "total_networks": 412,
                       "stats": {"total_networks": 412, "band_2_4ghz": 297, "band_5ghz": 109,
                                 "band_6ghz": 6, "open_networks": 38, "wep_networks": 2,
                                 "bluetooth_devices": 156, "cameras": 3},
                       "gps": {"connected": True, "has_fix": True,
                               "latitude": track[-1][0], "longitude": track[-1][1]}},
            "track": track, "nets": nets, "here": track[-1]}
    elif name == "netdiag":
        state.update(mode=ppd.MODE_NETDIAG, status="IDLE", wifi_text="WiFi: Office", quality=84,
                     ip="10.20.30.45")
        state["netdiag"] = {
            "data": {"eth": {"name": "eth0", "link_detected": True, "speed": "1000Mb/s",
                             "duplex": "Full", "mac": "dc:a6:32:4f:10:2e",
                             "ipv4": ["10.20.30.45/24"], "ip_method": "DHCP"},
                     "eth_count": 1,
                     "gateway": {"ip": "10.20.30.1", "ptr": "core-sw1.office.lan"},
                     "dns": ["10.20.30.2", "1.1.1.1"],
                     "lldp": {"installed": True,
                              "neighbor": {"switch_name": "core-sw1", "port_descr": "Gi1/0/17",
                                           "vlan_id": 30, "protocol": "LLDP",
                                           "mgmt_ip": "10.20.0.2"}}},
            "wifi": {"ssid": "Office", "signal": -58, "quality": 84, "band": 5,
                     "channel": 36, "rate": 433.3}}
    elif name == "offline":
        state.update(wifi=False, wifi_text="WiFi: disconnected", quality=None, status="IDLE",
                     says="Where did the Wi-Fi go? I will wait here, it always comes back.",
                     battery={"level": 9, "charging": False, "voltage": 3.41, "current_ma": -290.0,
                              "model": "PhotoPainter INA219"}, ip=None)
    elif name != "dashboard":
        raise ValueError(f"unknown scenario {name!r}")
    state["page_index"] = ppd.PAGES.index(state["page"]) + 1
    state["page_count"] = len(ppd.PAGES)
    return state


# ── the character ──────────────────────────────────────────────────────────

def _frame_for(status, woman=False):
    """A character frame the way shared.py loads it (and its colour twin)."""
    if woman:
        name = {"SSHBruteforce": "axe"}.get(status, "idle_laptop_happy")
        frame = Image.open(os.path.join(STATUS_DIR, "woman", name + ".png"))
        color = os.path.join(STATUS_DIR, "woman", "color", name + ".png")
        if os.path.exists(color):
            frame.info["ragnar_color_path"] = color
        return frame
    folder = status if os.path.isdir(os.path.join(STATUS_DIR, status)) else "IDLE"
    return Image.open(os.path.join(STATUS_DIR, folder, folder + "1.bmp"))


def _color_sprite_maker():
    """shared.SharedData.color_sprite without starting Ragnar, so the preview
    cuts the character out of its backdrop exactly as a unit does."""
    try:
        import shared
        sd = shared.SharedData.__new__(shared.SharedData)
        sd._color_sprite_cache = {}
        return sd.color_sprite
    except Exception:
        return None


def make_screen(epd=None):
    shared_data = SimpleNamespace(config={}, fontdir=None, staticpicdir=None, webdir=None)
    maker = _color_sprite_maker()
    if maker is not None:
        shared_data.color_sprite = maker
    return ppd.PhotoPainterScreen(shared_data=shared_data, epd=epd)


# ── output ───────────────────────────────────────────────────────────────

def upright(panel_frame, rotation):
    """Undo PhotoPainterScreen.to_native() so a portrait frame reads upright."""
    if rotation == 90:
        return panel_frame.rotate(-90, expand=True)
    if rotation == 270:
        return panel_frame.rotate(90, expand=True)
    if rotation == 180:
        return panel_frame.rotate(180)
    return panel_frame


def save_png(image, path, pure=False):
    """A small six-colour PNG: in the colours the paper shows (default), or
    in the exact RGB of the inks the panel is driven with (pure=True)."""
    img = ink.quantize_indices(image, "none") if pure else ink.preview_image(image)
    img.save(path, optimize=True)


def _caption(draw, xy, text, font, max_w):
    while text and font.getlength(text) > max_w:
        text = text[:-1]
    draw.text(xy, text, font=font, fill=(0, 0, 0))


def contact_sheet(items, path, pure=False):
    """Every frame at half size with its caption: landscape frames two to a
    row, then portrait frames three to a row."""
    pad, cap = 16, 24
    try:
        font = ImageFont.truetype(os.path.join(REPO, "resources", "fonts", "ArialB.TTF"), 15)
    except OSError:
        font = ImageFont.load_default()
    resample = getattr(Image, "Resampling", Image).LANCZOS
    land = [(img, text) for img, text in items if img.width >= img.height]
    port = [(img, text) for img, text in items if img.width < img.height]
    rows = [land[i:i + 2] for i in range(0, len(land), 2)] + \
           [port[i:i + 3] for i in range(0, len(port), 3)]
    width = 2 * 400 + 3 * pad
    height = pad + sum(cap + (r[0][0].height // 2) + pad for r in rows)
    sheet = Image.new("RGB", (width, height), (225, 225, 225))
    draw = ImageDraw.Draw(sheet)
    y = pad
    for row in rows:
        x = pad
        for img, text in row:
            look = img if pure else ink.preview_image(img).convert("RGB")
            thumb = look.resize((img.width // 2, img.height // 2), resample)
            _caption(draw, (x, y), text, font, thumb.width)
            sheet.paste(thumb, (x, y + cap))
            x += thumb.width + pad
        y += cap + row[0][0].height // 2 + pad
    sheet.save(path, optimize=True)


def render_previews(out_dir, rotations=(0, 90), woman=False, scenarios=None, pure=False):
    """Render every scenario at every rotation through the driver and the mock
    board, check the panel would show exactly what was drawn, and write the
    PNGs. Returns [(name, rotation, path)]."""
    os.makedirs(out_dir, exist_ok=True)
    mock = board.MockPhotoPainter(out_dir="")
    epd = ink.EPD(backend=mock)
    screen = make_screen(epd)
    written, sheet = [], []
    for name, caption in SCENARIOS:
        if scenarios and name not in scenarios:
            continue
        status = "SSHBruteforce" if name == "dashboard-attack" else "IDLE"
        frame = _frame_for(status, woman)
        for rotation in rotations:
            state = sample_state(name, rotation, frame)
            image = screen.render(state)
            if not ink.is_palette_exact(image):
                raise AssertionError(f"{name}: the frame uses colours the panel does not have")
            if screen.overflow:
                raise AssertionError(f"{name} at {rotation}: rows left out: {screen.overflow}")
            native = screen.to_native(image, rotation)
            epd.display(epd.getbuffer(native, dither="none"))
            shown = upright(mock.frames[-1], rotation)
            if shown.tobytes() != image.tobytes():
                raise AssertionError(f"{name}: the panel buffer does not decode to the frame drawn")
            suffix = "" if rotation == 0 else f"_r{rotation}"
            path = os.path.join(out_dir, f"{name}{suffix}.png")
            save_png(shown, path, pure)
            written.append((name, rotation, path))
            sheet.append((shown, caption + ("" if rotation == 0 else f" ({rotation} deg)")))
            del mock.frames[:]
    epd.module_exit()
    if sheet:
        contact_sheet(sheet, os.path.join(out_dir, "contact_sheet.png"), pure)
    return written


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--out", default="photopainter_preview", help="output directory")
    parser.add_argument("--rotation", type=int, choices=(0, 90, 180, 270), action="append",
                        help="rotation(s) to render (default 0 and 90)")
    parser.add_argument("--woman", action="store_true", help="draw the shieldmaiden character")
    parser.add_argument("--only", action="append", choices=[s for s, _ in SCENARIOS],
                        help="render only this scenario (repeatable)")
    parser.add_argument("--pure", action="store_true",
                        help="write the exact ink RGB values instead of the paper-like colours")
    args = parser.parse_args(argv)
    written = render_previews(args.out, tuple(args.rotation or (0, 90)), args.woman, args.only,
                              args.pure)
    for _name, _rotation, path in written:
        print(path)
    print(f"{len(written)} frames written to {os.path.abspath(args.out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
