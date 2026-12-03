#!/bin/bash
#
# set_display_mode.sh — switch ragnar.service between HEADLESS and DISPLAY mode,
# and persist the chosen display driver. Single source of truth for the mode
# switch, used by:
#   * scripts/ragnar-firstboot.sh   (ragnar.conf  display= at first boot)
#   * the AP onboarding portal       (/api/wifi/connect  "display" field)
#   * the web UI                     (Config -> Display)
#
# Ragnar has two entrypoints by design: headlessRagnar.py (never touches the
# EPD/GPIO — SharedData() builds the display at import time) and Ragnar.py (full
# display mode). The mode therefore lives in the systemd unit's ExecStart, not
# in a runtime flag, so switching means rewriting the unit. Keeping that in one
# place stops the installer, firstboot and the web UI from drifting apart.
#
# Usage:
#   set_display_mode.sh headless            [--no-restart]
#   set_display_mode.sh display <epd_type>  [--no-restart]
#
# Rewrites /etc/systemd/system/ragnar.service to match install_ragnar.sh, writes
# epd_type + display_enabled into config/shared_config.json (and mirrors epd_type
# into shared.py's default), daemon-reloads, and restarts the service unless
# --no-restart is given. Idempotent and safe to re-run.

set -u

RAGNAR_USER="ragnar"
# Default to the install this script lives in (scripts/..), not a hardcoded
# /home/ragnar/Ragnar: vendored installs (e.g. RaspyJack's vendor/ragnar) would
# otherwise get a unit pointing at an empty path and crash-loop.
# An explicit RAGNAR_PATH from the caller is always honoured as-is.
if [ -z "${RAGNAR_PATH:-}" ]; then
    RAGNAR_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)"
    [ -f "$RAGNAR_PATH/Ragnar.py" ] || RAGNAR_PATH="/home/${RAGNAR_USER}/Ragnar"
fi
UNIT="${RAGNAR_UNIT:-/etc/systemd/system/ragnar.service}"
LOG_TAG="ragnar-display-mode"

log() { logger -t "$LOG_TAG" -- "$*" 2>/dev/null; echo "[$LOG_TAG] $*"; }

MODE="${1:-}"
EPD=""
RESTART=1
# Parse remaining args: an epd_type (for display mode) and/or --no-restart.
shift || true
for arg in "$@"; do
    case "$arg" in
        --no-restart) RESTART=0 ;;
        *) [ -z "$EPD" ] && EPD="$arg" ;;
    esac
done

case "$MODE" in
    headless) ENTRYPOINT="headlessRagnar.py" ;;
    display)
        ENTRYPOINT="Ragnar.py"
        if [ -z "$EPD" ]; then
            log "display mode needs an epd_type (e.g. epd2in13_V4)"; exit 2
        fi
        ;;
    *)
        echo "usage: $0 headless|display [epd_type] [--no-restart]" >&2
        exit 2
        ;;
esac

if [ ! -f "$UNIT" ]; then
    log "ragnar.service unit not found at $UNIT — nothing to switch"; exit 1
fi

# ── Persist the display driver + mode into config ───────────────────────────
if [ "$MODE" = "display" ]; then
    CONF_JSON="$RAGNAR_PATH/config/shared_config.json"
    mkdir -p "$(dirname "$CONF_JSON")"
    python3 - "$CONF_JSON" "$EPD" <<'PY' 2>/dev/null || log "Could not write shared_config.json"
import json, os, sys
path, driver = sys.argv[1], sys.argv[2]
cfg = {}
if os.path.exists(path):
    try:
        with open(path) as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
cfg['epd_type'] = driver
cfg['display_enabled'] = True
with open(path, 'w') as f:
    json.dump(cfg, f, indent=4)
PY
    # Mirror into shared.py's default (used if the JSON is ever regenerated).
    [ -f "$RAGNAR_PATH/shared.py" ] && \
        sed -i "s/\"epd_type\": \"[^\"]*\"/\"epd_type\": \"$EPD\"/" "$RAGNAR_PATH/shared.py" 2>/dev/null || true
    chown -R "$RAGNAR_USER:$RAGNAR_USER" "$RAGNAR_PATH/config" 2>/dev/null || true
    log "Enabling display mode (driver '$EPD')"
    # A stock CardputerZero keeps the LCD and keyboard with its launcher.
    if [ "$EPD" = "st7789v2" ]; then
        bash "$RAGNAR_PATH/scripts/cardputer_takeover.sh" apply || log "CardputerZero takeover failed"
    fi
else
    CONF_JSON="$RAGNAR_PATH/config/shared_config.json"
    if [ -f "$CONF_JSON" ]; then
        python3 - "$CONF_JSON" <<'PY' 2>/dev/null || true
import json, os, sys
path = sys.argv[1]
try:
    with open(path) as f:
        cfg = json.load(f)
except Exception:
    cfg = {}
cfg['display_enabled'] = False
with open(path, 'w') as f:
    json.dump(cfg, f, indent=4)
PY
        chown -R "$RAGNAR_USER:$RAGNAR_USER" "$RAGNAR_PATH/config" 2>/dev/null || true
    fi
    log "Enabling headless mode"
fi

# ── Rewrite the systemd unit (mirrors install_ragnar.sh's setup_services) ────
# Was it set up for the PhotoPainter? (see STOP_TIMEOUT below)
HAD_POWER_OFF=0
grep -q 'photopainter_display\.py --power-off' "$UNIT" 2>/dev/null && HAD_POWER_OFF=1
{
    cat <<EOF
[Unit]
Description=ragnar Service
After=network.target

[Service]
ExecStartPre=-/bin/bash -c '${RAGNAR_PATH}/kill_port_8000.sh; ip link set mon0 down >/dev/null 2>&1; iw dev mon0 del >/dev/null 2>&1; systemctl stop pwnagotchi 2>/dev/null; systemctl stop bettercap 2>/dev/null; true'
EOF
    if [ "$MODE" = "display" ] && [ "$EPD" = "epd7in3e" ]; then
        # The PhotoPainter's colour panel is refreshed in full every time:
        # no wipe on start (it would only add a 12 s white flash).
        :
    elif [ "$MODE" = "display" ]; then
        # Wipe the panel once on start, in a separate process (GPIO pins conflict
        # if shared with Display's EPDHelper). '-' so a failure never blocks start.
        echo "ExecStartPre=-/usr/bin/python3 -OO ${RAGNAR_PATH}/wipe_epd.py"
    else
        # Make headless explicit in the unit too (the entrypoint also sets it);
        # SharedData() inits the EPD at import, which would seize SPI0/GPIO.
        echo "Environment=RAGNAR_HEADLESS=1"
    fi
    STOP_TIMEOUT=5
    STOP_POST=0
    if [ "$MODE" = "display" ] && [ "$EPD" = "epd7in3e" ]; then
        # A PhotoPainter refresh takes ~12 s and has to end with the panel
        # asleep: time for one under way to finish (see install_ragnar.sh).
        STOP_TIMEOUT=30
        STOP_POST=1
    elif [ "$HAD_POWER_OFF" = "1" ]; then
        # Leaving the PhotoPainter: the Ragnar that stops next still drives it
        # and stops under this unit. Headless on the same board keeps the
        # power-off too (the panel is still there); another screen only the time.
        STOP_TIMEOUT=30
        [ "$MODE" = "headless" ] && STOP_POST=1
    fi
    cat <<EOF
ExecStart=/usr/bin/python3 -OO ${RAGNAR_PATH}/${ENTRYPOINT}
WorkingDirectory=${RAGNAR_PATH}
StandardOutput=inherit
StandardError=inherit
Restart=always
RestartSec=3
User=root
TimeoutStopSec=${STOP_TIMEOUT}
KillMode=mixed
EOF
    if [ "$STOP_POST" = "1" ]; then
        # ...and the panel's supply off once Ragnar has stopped, however it stopped
        # (its messages go to the journal: journalctl -t ragnar-photopainter)
        echo "ExecStopPost=-/usr/bin/systemd-cat -t ragnar-photopainter /usr/bin/python3 ${RAGNAR_PATH}/photopainter_display.py --power-off"
    fi
    cat <<EOF

[Install]
WantedBy=multi-user.target
EOF
} > "$UNIT"

log "Wrote $UNIT (ExecStart -> $ENTRYPOINT)"

systemctl daemon-reload 2>/dev/null || true

if [ "$RESTART" = "1" ]; then
    log "Restarting ragnar.service"
    systemctl restart ragnar.service 2>/dev/null || \
        log "Could not restart ragnar.service (it will come up on next boot)"
else
    log "Service not restarted (--no-restart); change applies on next start"
fi
