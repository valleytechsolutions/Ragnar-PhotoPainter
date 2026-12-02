# Waveshare RPi Zero PhotoPainter

This fork of Ragnar runs on the
[Waveshare RPi Zero PhotoPainter](https://www.waveshare.com/rpi-zero-photopainter-acce.htm):
a Raspberry Pi Zero 2 W carrier board with a **7.3" six-colour e-Paper panel**
(800×480; black, white, yellow, red, blue and green), two keys, a battery monitor
and a real-time clock.

Ragnar is by **Pierre Gode** ([PierreGode/Ragnar](https://github.com/PierreGode/Ragnar)).
This port is unofficial: it only adds the PhotoPainter as a display. Report
PhotoPainter problems to this fork, not to Ragnar's issue tracker.

> [!IMPORTANT]
> The port was built against Waveshare's published driver, pin map and schematic,
> and tested end to end on a simulated board (every frame below went through the
> real driver into a model of the panel). It has not yet run on a physical
> PhotoPainter. Two details in particular still need confirming on real hardware:
> the key pins (BCM 5 and 6, read from the schematic) and the sign of the battery
> current while charging. Both can be changed without editing code (see
> [Settings](#settings)).

<table>
  <tr>
    <td><img src="images/photopainter/dashboard.png" width="400" alt="Dashboard, idle"/></td>
    <td><img src="images/photopainter/dashboard-attack.png" width="400" alt="Dashboard during an attack, with findings in colour"/></td>
  </tr>
  <tr>
    <td><img src="images/photopainter/network.png" width="400" alt="Network screen: hosts, credentials and findings"/></td>
    <td><img src="images/photopainter/system.png" width="400" alt="System screen: network, device, power and panel facts"/></td>
  </tr>
</table>

---

## What you get

- **Screens made for the panel.** Three screens at the panel's full 800×480:
  **Dashboard** (the Viking or the shieldmaiden, Ragnar's status and remark, ten
  counters), **Network** (live hosts with open ports and vulnerability tags,
  credentials by protocol, findings) and **System** (network, device, power and
  panel facts). Wardriving and the
  [network diagnostic mode](nettools.md#-on-screen-network-diagnostic-mode) take
  over the dashboard while they run.
- **Colour that means something.** Red is for vulnerabilities, zombies and
  problems, green for credentials and good state, blue for network facts, yellow
  for highlights (coins, level). The character is shown in colour.
- **Exact colours.** Every screen is drawn with the six inks only, so the driver
  sends it to the panel pixel for pixel, with no dithering noise in text or
  icons. Only pictures (the character art) are dithered, with an ordered dither
  that keeps grey areas black and white instead of speckled.
- **Refreshes that respect the panel.** A refresh redraws the whole panel and
  flashes for about 12 seconds, and this panel has no partial refresh. Ragnar
  therefore redraws only when something it shows has changed, waits between
  redraws, and keeps the panel asleep with its supply switched off in between
  (see [When the panel refreshes](#when-the-panel-refreshes)).
- **The two keys.** KEY1 refreshes now, KEY2 shows the next screen.
- **Battery.** The board's INA219 battery monitor is read like Waveshare's UPS
  HAT (C): the header shows the charge, and the System screen the voltage and
  current.
- **Portrait or landscape.** Every screen also has a portrait layout
  (480×800) for a frame standing on its short side.
- **Web preview.** The web UI's screen preview shows the frame the panel shows,
  in colours close to how the paper looks.

<p>
  <img src="images/photopainter/portrait.png" width="240" alt="Dashboard in portrait"/>
  <img src="images/photopainter/wardriving.png" width="400" alt="Wardriving screen with the map of located networks"/>
</p>

---

## What you need

- The PhotoPainter with a **Raspberry Pi Zero 2 W** on it. Ragnar needs a 64-bit
  Raspberry Pi OS, so a first-generation Pi Zero W will not do.
- A microSD card with **64-bit Raspberry Pi OS** (Lite is enough), with the user
  name and host name set to `ragnar`, as for any Ragnar install (see
  [Supported Platforms](../README.md#-supported-platforms--prerequisites)).
- Optional: the board's battery.

Ragnar must be the only program driving the panel. If you set up Waveshare's
photo-frame scripts before, remove their crontab entry (`crontab -e`) first.

---

## Install

On the Pi:

```bash
wget https://raw.githubusercontent.com/valleytechsolutions/Ragnar-PhotoPainter/main/install_ragnar.sh
sudo chmod +x install_ragnar.sh && sudo ./install_ragnar.sh
```

At **Select installation profile**, choose
**8) Waveshare RPi Zero PhotoPainter**. The installer sets up Ragnar for the
board's panel (`epd7in3e`), enables SPI and I2C, installs the driver's
dependencies and skips the PiSugar step (the board has its own battery monitor).
Reboot when it finishes. The first frame appears a minute or two after Ragnar
starts, once it has something to show.

For an unattended install:

```bash
sudo RAGNAR_PROFILE=photopainter ./install_ragnar.sh --unattended
```

Both the installer and `update_ragnar.sh` install and update from this fork.

### An existing install of this fork

- **Installed headless?** Run `sudo ./installhead.sh epd7in3e` in the Ragnar
  folder (`/home/ragnar/Ragnar`). It enables SPI and I2C, sets the display and
  switches Ragnar to display mode.
- **Installed with another screen?** In the web UI open **Config → Display**,
  choose **7.3" Waveshare PhotoPainter colour e-Paper (800x480)** and save.
  Ragnar restarts on the new display.

The 7.3" panel is not auto-detected: always choose it by name.

### Check the panel

To check the panel on its own (Ragnar must be stopped, it holds the panel's
pins):

```bash
sudo systemctl stop ragnar
cd /home/ragnar/Ragnar
sudo python3 photopainter_display.py --test     # six labelled colour bars
sudo systemctl start ragnar
```

If the bars show in the right colours, the panel, its power switch and SPI
all work.

---

## The keys

| Key | Pin (BCM) | Press | Hold (1.2 s) |
|---|---|---|---|
| KEY1 | 5 | Refresh the panel now | Refresh the panel now |
| KEY2 | 6 | Next screen: Dashboard, Network, System | Back to the Dashboard |

A key press refreshes at once, even during quiet hours, but not sooner than
5 seconds after the previous refresh ended. Presses made while the panel is
refreshing are acted on when it finishes, so pressing KEY2 twice moves two
screens on with a single refresh. In network diagnostic mode KEY2 refreshes
the one diagnostic screen.

To test the keys on their own:

```bash
sudo systemctl stop ragnar
sudo python3 /home/ragnar/Ragnar/photopainter_buttons.py    # prints each press, Ctrl+C to quit
sudo systemctl start ragnar
```

If nothing prints, set the right pins in [Settings](#settings). A pin that
reads "pressed" the whole time is ignored rather than flooding Ragnar with
presses.

---

## When the panel refreshes

Waveshare's [7.3inch e-Paper (E) manual](https://www.waveshare.com/wiki/7.3inch_e-Paper_HAT_(E)_Manual)
asks for at least 180 seconds between refreshes, for a refresh at least once
every 24 hours, and for the panel to be put to sleep or switched off between
refreshes. Ragnar's rules follow that:

| What changed | Refresh |
|---|---|
| Nothing | Every 6 hours (**Refresh At Least Every**), so the clock and battery stay current, and always at least once a day |
| Something ordinary: Ragnar's status or remark, the counters, signal strength, battery level | 5 minutes after the last refresh (**Refresh Interval**) |
| Something important: new credentials, vulnerabilities or zombies, Wi-Fi lost or back, AP mode, battery below 15 %, wardriving or network diagnostics starting or stopping, a new screen or rotation | 3 minutes after the last refresh (**Minimum Gap**) |
| A key press | At once |

**Quiet hours** (for example `23:00-07:00`) hold every automatic refresh in that
window. The keys still work, and a panel that has gone 24 hours without a
refresh is refreshed anyway.

After each refresh the panel is put into deep sleep and its supply is switched
off. If the panel stops answering (unplugged, or out of power), Ragnar keeps the
web preview current, shows the error in red in the preview's footer, and tries
the panel again after 1, 2, 5, 10 and then every 30 minutes, or at once on a key
press.

---

## Settings

In the web UI under **Config → PhotoPainter** (shown when the PhotoPainter is the
selected display). They apply without a restart.

| Setting | Config key | Default | |
|---|---|---|---|
| Refresh Interval (s) | `photopainter_refresh_interval` | 300 | Ordinary changes. At least 180. |
| Minimum Gap for Important Changes (s) | `photopainter_min_refresh_gap` | 180 | At least 180 (Waveshare's minimum). |
| Refresh At Least Every (s) | `photopainter_max_refresh_age` | 21600 | At most 86400 (one day). |
| Quiet Hours | `photopainter_quiet_hours` | empty | `HH:MM-HH:MM`, may wrap past midnight. |
| Board Keys | `photopainter_keys_enabled` | on | Turns both keys off. |
| KEY1 GPIO (BCM) | `photopainter_key1_gpio` | 5 | `-1` turns the key off. |
| KEY2 GPIO (BCM) | `photopainter_key2_gpio` | 6 | `-1` turns the key off. |

Also useful:

- **Config → Display → Flip Display Output**: 180° for a frame hung upside down,
  90° or 270° for portrait (whichever puts the text upright).
- **Config → Display → Waveshare UPS HAT Battery** (`ups_hat_monitor`): reads the
  board's battery monitor. On by default.
- **Viking or shieldmaiden**: the character follows the unit's gender, as on
  Ragnar's other screens. Set `mesh_viking_gender` to `female` (**Mesh** tab) for
  the shieldmaiden.

<img src="images/photopainter/shieldmaiden.png" width="400" alt="Dashboard with the shieldmaiden"/>

---

## Battery and clock

The battery monitor is an INA219 on I2C bus 1 at address `0x43`, the same chip
and address as Waveshare's UPS HAT (C), and it is read the same way (Waveshare's
own percentage formula). The header shows the charge and a bolt while charging;
the System screen shows voltage and current. If the bolt shows while running on
battery instead of while charging, please report it: the current's sign on this
board is not confirmed yet.

The board also has a DS3231 real-time clock (I2C `0x68`). Ragnar does not need
it. To have the Pi keep the time without a network, enable it with the standard
overlay: add `dtoverlay=i2c-rtc,ds3231` to `/boot/firmware/config.txt` and reboot.

---

## Looking after the panel

From Waveshare's manual:

- Use it indoors, out of direct sunlight. Strong light over time damages the
  panel for good.
- In the cold the colours can come out with a cast. Let the frame sit at room
  temperature for a few hours and refresh again.
- Before storing the frame for a long time, clear the panel:

  ```bash
  sudo systemctl stop ragnar
  sudo python3 /home/ragnar/Ragnar/photopainter_display.py --clear
  ```

  The panel keeps a white screen with its power off. Store it face up.

---

## Troubleshooting

| What you see | What to do |
|---|---|
| The panel never changes | Is Ragnar set to this display? `grep epd_type /home/ragnar/Ragnar/config/shared_config.json` should show `epd7in3e`. Then run the [panel check](#check-the-panel). |
| The panel check says it could not open the panel | Enable SPI (`sudo raspi-config nonint do_spi 0`) and reboot. Make sure Ragnar and any other panel program are stopped. |
| The web preview's footer shows "Panel: …" in red | The panel did not answer. Check the panel's ribbon cable, then press KEY1 to try again at once. `journalctl -u ragnar` shows the error. |
| Garbled or half-drawn frames | Another program is driving the panel too. Remove Waveshare's demo crontab entries. |
| The keys do nothing | Test them with `photopainter_buttons.py` (see [The keys](#the-keys)) and set the pins in Config → PhotoPainter. |
| No battery shown | `sudo i2cdetect -y 1` should list `43`. If it does not, enable I2C (`sudo raspi-config nonint do_i2c 0`) and reboot. |

---

## Running without the board

The driver has a mock board, so the screens can be developed and checked on any
computer:

```bash
python3 scripts/photopainter_preview.py --out /tmp/pp       # every screen, as PNG
python3 scripts/photopainter_preview.py --woman --only dashboard --out /tmp/pp
```

`RAGNAR_EPD_MOCK=1` makes Ragnar itself use the mock board; with
`PHOTOPAINTER_MOCK_DIR=/some/folder` each frame the panel would show is also
written there as a PNG, and `PHOTOPAINTER_MOCK_BUSY_MS` sets how long a mock
refresh takes. The tests are in `tests/test_photopainter.py`.

---

## How it fits into Ragnar

| File | What it does |
|---|---|
| `resources/waveshare_epd/epd7in3e.py` | The panel driver: Waveshare's command sequence, with timeouts on every busy wait, a lock, and exact six-ink colour mapping and dithering |
| `resources/waveshare_epd/epdconfig_photopainter.py` | The board's pins (panel power on BCM 27, not 18 as on Waveshare's HATs) and the mock board |
| `photopainter_display.py` | The screens, the refresh rules, the panel check (`--test`, `--clear`) |
| `photopainter_buttons.py` | KEY1 and KEY2 |
| `display.py` | Hands the PhotoPainter to `photopainter_display.py` instead of its usual once-a-second loop |
| `scripts/photopainter_preview.py` | Renders every screen to PNG from sample data |

Credits: Ragnar by Pierre Gode; the panel's command sequence from Waveshare's
`epd7in3e.py` (Waveshare team); Ragnar's original idea from
[Bjorn](https://github.com/infinition/Bjorn) by infinition.
