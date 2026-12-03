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
> the key pins (BCM 5 and 6, read from the schematic), which can be changed in
> [Settings](#settings) if they turn out wrong, and the sign of the battery
> current while charging (see [Battery and clock](#battery-and-clock): if the
> charging bolt shows the wrong way round, please report it).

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
  panel facts). Wardriving takes over the dashboard while it runs; the
  [network diagnostic mode](nettools.md#-on-screen-network-diagnostic-mode)
  takes over the whole display (it has one screen).
- **Colour that means something.** Red is for vulnerabilities, zombies and
  problems, green for credentials and good state, blue for network facts, yellow
  for highlights (coins, level). The character is shown in colour.
- **Exact colours.** Every screen is drawn with the six inks only, so the driver
  sends it to the panel pixel for pixel, with no dithering noise in text or
  icons. Only pictures (the character art) are dithered, with an ordered dither
  that keeps grey areas black and white instead of speckled.
- **Refreshes that respect the panel.** A refresh redraws the whole panel and
  flashes for about 12 seconds, and this panel has no partial refresh. Ragnar
  therefore redraws only when something on the screen being shown has changed,
  waits between redraws (across restarts too), and keeps the panel asleep with
  its supply switched off in between and after it stops (see
  [When the panel refreshes](#when-the-panel-refreshes)).
- **The two keys.** KEY1 refreshes now, KEY2 shows the next screen.
- **Battery.** The board's INA219 battery monitor is read like Waveshare's UPS
  HAT (C): the header shows the charge, and the System screen the voltage and
  current.
- **Portrait or landscape.** Every screen also has a portrait layout
  (480×800) for a frame standing on its short side.
- **Web preview.** The web UI's screen preview shows the frame the panel shows,
  in colours close to how the paper looks. If the panel stops answering, the
  preview's footer says so in red (the panel itself is never sent its own
  error, which would stay on the paper after the problem is gone).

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

### The easy way: a ready-to-flash image

The fork's Releases page has `RagnarPhotoPainter-arm64.img.xz`: Raspberry Pi OS
Lite (64-bit) with Ragnar already installed for the PhotoPainter.

1. In [Raspberry Pi Imager](https://www.raspberrypi.com/software/) choose
   **Choose OS → Use custom** and pick the downloaded `.img.xz`. Optionally set
   your Wi-Fi (and your own username and password) in its settings.
2. Write the card, put it in the PhotoPainter and switch it on. The panel shows
   Ragnar a few minutes later.
3. Log in as `ragnar` / `ragnar` (change it with `passwd`); SSH is on. The web
   UI is at `http://ragnar.local:8000`. With no Wi-Fi set, join the `Ragnar`
   network (password `ragnarconnect`) and open `http://192.168.4.1:8000` to
   choose one.

The image is built by `.github/workflows/build-photopainter-image.yml` with
`scripts/build_photopainter_image.sh`, which runs this installer inside Raspberry
Pi OS Lite (pushing a `photopainter-image-v*` tag, or the
`photopainter-image-release` branch, makes a draft release).

### With the installer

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
starts, once it has something to show (or, if the panel refreshed less than
3 minutes before, once 3 minutes have passed).

For an unattended install:

```bash
sudo RAGNAR_PROFILE=photopainter ./install_ragnar.sh --unattended
```

Both the installer and `update_ragnar.sh` install and update from this fork.

### An existing install of this fork

- **Installed headless?** Run `sudo ./installhead.sh epd7in3e` in the Ragnar
  folder (`/home/ragnar/Ragnar`). It enables SPI and I2C, sets the display and
  switches Ragnar to display mode.
- **Installed with another screen?** In the web UI open **Config → Advanced**,
  and in the **Display** section choose
  **7.3" Waveshare PhotoPainter colour e-Paper (800x480)** and save. Ragnar
  restarts on the new display.

The 7.3" panel is not auto-detected: always choose it by name.

### Already running upstream Ragnar?

The installer reuses an existing `/home/ragnar/Ragnar`. If that is upstream
Ragnar (or anything else without this fork's PhotoPainter files), choosing
option 8 stops with a message before changing anything, rather than set up a
panel it has no driver for. Move the old install aside and run the installer
again; the old install, with its `data/` folder (scan results, loot, the
database) and its `config/` folder, stays in `Ragnar.old`:

```bash
sudo systemctl stop ragnar
sudo mv /home/ragnar/Ragnar /home/ragnar/Ragnar.old
sudo ./install_ragnar.sh
```

The new install starts with default settings and **no web login**: set the
login again first (anyone on the network can open the web UI until you do),
then your other settings.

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
all work. If Ragnar is still running, the command says so and stops. If the
panel refreshed less than 3 minutes before, the command says
so and waits until 3 minutes have passed, as Waveshare asks (Ctrl+C cancels
without touching the panel). When something is wrong it prints the error and
what to do about it (see [Troubleshooting](#troubleshooting)).

---

## The keys

| Key | Pin (BCM) | Press | Hold (1.2 s) |
|---|---|---|---|
| KEY1 | 5 | Refresh the panel now | Refresh the panel now |
| KEY2 | 6 | Next screen: Dashboard, Network, System | Back to the Dashboard |

A key press refreshes at once, even during quiet hours, but not sooner than
5 seconds after the previous refresh ended, and at most three key presses
refresh the panel in any 3 minutes: a fourth is acted on once the first of the
three is 3 minutes old. Presses made while the panel is refreshing (or waiting)
are acted on together, so pressing KEY2 twice moves two screens on with a
single refresh. In network diagnostic mode KEY2 refreshes the one diagnostic
screen.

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
| Something ordinary: Ragnar's status or remark, the counters, the signal bars, the address, battery level, the facts and settings on the System screen, the diagnostic screen's facts | 5 minutes after the last refresh (**Refresh Interval**) |
| Something important: new credentials, vulnerabilities or zombies, Wi-Fi lost or back, AP mode, battery below 15 %, wardriving or network diagnostics starting or stopping, a new screen or rotation | 3 minutes after the last refresh (**Minimum Gap**) |
| A key press | At once (at most three in any 3 minutes, see [The keys](#the-keys)) |

Only what the screen being shown draws counts. Ragnar's remarks change every few
seconds but are only on the Dashboard, and the counters only on the Dashboard
and the Network screen; on the System screen a change counts when the CPU
temperature has moved by 5 °C since the last refresh, memory by 10 % or disk
use by 5 %, or another hour of uptime passes. The signal bars change only once
the signal is clearly past a step, so a signal that hovers at a step does not
flip them back and forth.

**Quiet hours** (for example `23:00-07:00`) hold every automatic refresh in that
window. The keys still work, and a panel that has gone 24 hours without a
refresh is refreshed anyway.

**Restarts.** The time of the last refresh is kept in
`data/photopainter_state.json`, so restarting Ragnar (or the Pi) does not
refresh the panel any sooner: the first frame after a restart still waits for
the 3-minute gap and for quiet hours to end. With no record, or one more than a
day old, the first frame goes out as soon as Ragnar has something to show.

After each refresh the panel is put into deep sleep and its supply is switched
off. If the panel stops answering (unplugged, or out of power), Ragnar keeps the
web preview current, shows the error in red in the preview's footer, and tries
the panel again after 3, 5, 10 and then every 30 minutes, or at once on a key
press.

**Stopping.** Ragnar never starts a refresh once it has been asked to stop,
and one already under way is given time to finish (`ragnar.service` allows
30 seconds to stop on the PhotoPainter, instead of 5). Once Ragnar has stopped,
however it stopped, `ragnar.service` runs
`photopainter_display.py --power-off` to make sure the panel's supply is off
(its messages: `journalctl -t ragnar-photopainter`). Switching the display to
headless keeps both; switching to another screen keeps the 30 seconds (until
the display is changed again), so the PhotoPainter Ragnar still finishes
cleanly.

---

## Settings

In the web UI under **Config → Advanced**, in the **PhotoPainter** section
(shown when the PhotoPainter is the selected display). They apply without a
restart.

| Setting | Config key | Default | |
|---|---|---|---|
| Refresh Interval (s) | `photopainter_refresh_interval` | 300 | Ordinary changes. At least 180. |
| Minimum Gap for Important Changes (s) | `photopainter_min_refresh_gap` | 180 | At least 180 (Waveshare's minimum). |
| Refresh At Least Every (s) | `photopainter_max_refresh_age` | 21600 | At most 86400 (one day). |
| Quiet Hours | `photopainter_quiet_hours` | empty | `HH:MM-HH:MM` on the 24-hour clock, may wrap past midnight; `24:00` as the end means midnight. `23-7`, `23.00-07.00` and `23h-7h` work too. A value that is not a time range is refused when you save. |
| Board Keys | `photopainter_keys_enabled` | on | Turns both keys off. |
| KEY1 GPIO (BCM) | `photopainter_key1_gpio` | 5 | `-1` turns the key off. |
| KEY2 GPIO (BCM) | `photopainter_key2_gpio` | 6 | `-1` turns the key off. |

The System screen shows the quiet hours as Ragnar reads them, and which keys
actually work (`KEY1 refresh, KEY2 next`, `KEY1 only (refresh)`,
`KEY2 only (next screen)`, `unavailable` or `off`; `off` when the keys are
turned off or both pins are `-1`).

Also useful:

- **Config → Advanced → Display → Flip Display Output**: 180° for a frame hung
  upside down, 90° or 270° for portrait (whichever puts the text upright).
- **Config → Advanced → Display → Waveshare UPS HAT Battery**
  (`ups_hat_monitor`): reads the board's battery monitor. On by default.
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
| The panel check prints "SPI is off" | Enable SPI (`sudo raspi-config nonint do_spi 0`) and reboot. |
| The panel check prints "Ragnar is running and holds the panel's pins" | Stop Ragnar first: `sudo systemctl stop ragnar`. |
| The panel check prints "Another program holds the panel's pins" | Ragnar (or another panel program) is still running: `sudo systemctl stop ragnar`, and stop Waveshare's demo if you set it up. |
| The panel check prints "The panel did not answer" | The panel's BUSY line never released: no panel, no power to it, or not a PhotoPainter. Check that the panel's ribbon cable is pushed fully into its connector and latched. |
| The panel check prints "is missing" or "No GPIO library" | Install the GPIO and SPI libraries: `sudo apt install python3-gpiozero python3-lgpio python3-spidev`. |
| The panel check says it is waiting | The panel refreshed less than 3 minutes before; it starts by itself when the 3 minutes are up. |
| The web preview's footer shows "Panel: …" in red | The panel did not answer. Check the panel's ribbon cable, then press KEY1 to try again at once. `/home/ragnar/Ragnar/data/logs/photopainter_display.py.log` has the error. |
| Quiet hours have no effect | The System screen shows "not a time range" in red when Ragnar cannot read the value (the web UI refuses such a value when you save). Use the 24-hour clock, for example `23:00-07:00`. |
| The installer stops with "without PhotoPainter support" | `/home/ragnar/Ragnar` is another Ragnar install: see [Already running upstream Ragnar?](#already-running-upstream-ragnar). |
| `systemctl stop ragnar` takes up to 30 seconds | Expected: a refresh under way is allowed to finish (see [When the panel refreshes](#when-the-panel-refreshes)). |
| Garbled or half-drawn frames | Another program is driving the panel too. Remove Waveshare's demo crontab entries. |
| The keys do nothing | Test them with `photopainter_buttons.py` (see [The keys](#the-keys)) and set the pins in **Config → Advanced → PhotoPainter**. The System screen shows which keys work. |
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
| `resources/waveshare_epd/epdconfig_photopainter.py` | The board's pins (panel power on BCM 27, not 18 as on Waveshare's HATs), switching the panel's supply off, and the mock board |
| `photopainter_display.py` | The screens, the refresh rules, the panel check and care (`--test`, `--clear`, `--power-off`) |
| `photopainter_buttons.py` | KEY1 and KEY2 |
| `display.py` | Hands the PhotoPainter to `photopainter_display.py` instead of its usual once-a-second loop |
| `Ragnar.py` | On the PhotoPainter, tells the screen loop to stop first when Ragnar stops, so no refresh starts during the stop |
| `scripts/photopainter_preview.py` | Renders every screen to PNG from sample data |

Credits: Ragnar by Pierre Gode; the panel's command sequence from Waveshare's
`epd7in3e.py`, and the board's pin map and GPIO/SPI calls from the `epdconfig.py`
of their [RPi Zero PhotoPainter](https://github.com/waveshareteam/RPi_Zero_PhotoPainter)
demo (Waveshare team); Ragnar's original idea from
[Bjorn](https://github.com/infinition/Bjorn) by infinition.
