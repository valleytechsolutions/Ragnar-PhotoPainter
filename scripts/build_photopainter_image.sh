#!/bin/bash
#
# build_photopainter_image.sh — a ready-to-flash SD-card image for the
# Waveshare RPi Zero PhotoPainter: Raspberry Pi OS Lite (64-bit) with Ragnar
# installed for the board's 7.3" panel (installer profile "photopainter").
# Flash it, boot it, and the panel shows Ragnar.
#
# It runs Ragnar's own installer inside the image, in its --image-build mode
# (the mode the Ragnar OS images use): units are enabled, never started, and
# scripts/ragnar-firstboot.sh finishes the per-device parts on first boot.
#
# Needs: an arm64 Linux host (a Raspberry Pi 4/5, or GitHub's ubuntu-24.04-arm
# runner), root, and curl, xz, parted, e2fsprogs, losetup; zerofree is used when
# present. See .github/workflows/build-photopainter-image.yml.
#
#   sudo REF=main scripts/build_photopainter_image.sh
#
# Environment:
#   REPO_URL   Ragnar repository to install (default: this fork)
#   REF        branch to install and to update from later (default: main)
#   OUT        output folder (default: ./out)
#   WORK       scratch folder, needs ~12 GB (default: ./work)
#   BASE_URL   Raspberry Pi OS Lite arm64 image (default: the latest)
#   GROW_MB    extra space for Ragnar in the image (default: 6144)
#   WIFI_COUNTRY  regulatory domain until set in Raspberry Pi Imager (default: US)
#   IMAGE_NAME  output name without extension (default: RagnarPhotoPainter-arm64)

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/valleytechsolutions/Ragnar-PhotoPainter.git}"
REF="${REF:-main}"
OUT="$(realpath -m "${OUT:-out}")"
WORK="$(realpath -m "${WORK:-work}")"
BASE_URL="${BASE_URL:-https://downloads.raspberrypi.com/raspios_lite_arm64_latest}"
GROW_MB="${GROW_MB:-6144}"
WIFI_COUNTRY="${WIFI_COUNTRY:-US}"
IMAGE_NAME="${IMAGE_NAME:-RagnarPhotoPainter-arm64}"

ROOT="$WORK/root"
IMG="$WORK/$IMAGE_NAME.img"
LOOP=""

say()  { echo "==> $*"; }
fail() { echo "::error::$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run as root (sudo)"
[ "$(uname -m)" = aarch64 ] || fail "needs an arm64 host: the image's programs run natively in a chroot"
for tool in curl xz parted e2fsck resize2fs losetup chroot sha256sum; do
    command -v "$tool" >/dev/null || fail "missing tool: $tool"
done

cleanup() {
    set +e
    for m in boot/firmware dev/pts dev proc sys; do
        mountpoint -q "$ROOT/$m" && umount -l "$ROOT/$m"
    done
    mountpoint -q "$ROOT" && umount -l "$ROOT"
    [ -n "$LOOP" ] && losetup -d "$LOOP"
}
trap cleanup EXIT

mkdir -p "$OUT" "$WORK" "$ROOT"

# ── 1. Raspberry Pi OS Lite, checked against its published checksum ─────────
say "Downloading Raspberry Pi OS Lite (64-bit)"
FINAL_URL="$(curl -fsSL -o /dev/null -w '%{url_effective}' "$BASE_URL")"
echo "    $FINAL_URL"
curl -fL --retry 3 -o "$WORK/base.img.xz" "$FINAL_URL"
WANT="$(curl -fsSL --retry 3 "$FINAL_URL.sha256" | awk '{print $1}')"
HAVE="$(sha256sum "$WORK/base.img.xz" | awk '{print $1}')"
[ -n "$WANT" ] && [ "$WANT" = "$HAVE" ] || fail "checksum mismatch for $FINAL_URL"
echo "BASE_IMAGE=$(basename "$FINAL_URL")" > "$OUT/build-info.txt"

say "Unpacking and making room for Ragnar (+${GROW_MB} MB)"
xz -dc "$WORK/base.img.xz" > "$IMG"
rm -f "$WORK/base.img.xz"
truncate -s "+${GROW_MB}M" "$IMG"
parted -s "$IMG" resizepart 2 100%
LOOP="$(losetup -fP --show "$IMG")"
e2fsck -fy "${LOOP}p2" || [ $? -le 1 ]
resize2fs "${LOOP}p2"

mount "${LOOP}p2" "$ROOT"
mkdir -p "$ROOT/boot/firmware"
mount "${LOOP}p1" "$ROOT/boot/firmware"
for m in dev dev/pts proc sys; do mount --bind "/$m" "$ROOT/$m"; done

# Name resolution inside the chroot, and no service may start during the build.
if [ -e "$ROOT/etc/resolv.conf" ] || [ -L "$ROOT/etc/resolv.conf" ]; then
    mv "$ROOT/etc/resolv.conf" "$ROOT/etc/resolv.conf.ragnar-build"
fi
cp -L /etc/resolv.conf "$ROOT/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' > "$ROOT/usr/sbin/policy-rc.d"
chmod +x "$ROOT/usr/sbin/policy-rc.d"

say "Image contents before the install"
grep PRETTY_NAME "$ROOT/etc/os-release" | tee -a "$OUT/build-info.txt"
echo "    user 1000: $(chroot "$ROOT" getent passwd 1000 || echo none)"

# ── 2. Inside the image: the account, Ragnar, the PhotoPainter set-up ────────
cat > "$ROOT/tmp/ragnar-stage.sh" <<'STAGE'
#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 LANG=C.UTF-8
USER_NAME=ragnar

# The login: ragnar / ragnar (changed with passwd; a user set in Raspberry Pi
# Imager replaces it). Raspberry Pi OS ships a placeholder first user (uid
# 1000) that a first-boot wizard renames; it becomes ragnar here instead, so
# the first boot never stops to ask for an account.
if ! id "$USER_NAME" >/dev/null 2>&1; then
    old="$(getent passwd 1000 | cut -d: -f1 || true)"
    if [ -n "$old" ]; then
        usermod -l "$USER_NAME" -d "/home/$USER_NAME" -m "$old"
        getent group "$old" >/dev/null && groupmod -n "$USER_NAME" "$old"
    else
        useradd -m -s /bin/bash "$USER_NAME"
    fi
fi
echo "$USER_NAME:$USER_NAME" | chpasswd
usermod -s /bin/bash "$USER_NAME"
for g in sudo adm dialout cdrom audio video plugdev games users input render netdev spi i2c gpio; do
    getent group "$g" >/dev/null && usermod -aG "$g" "$USER_NAME"
done
systemctl disable userconfig.service >/dev/null 2>&1 || true
rm -f /etc/ssh/sshd_config.d/rename_user.conf
systemctl enable ssh >/dev/null 2>&1 || true

echo ragnar > /etc/hostname
if grep -q '^127\.0\.1\.1' /etc/hosts; then
    sed -i 's/^127\.0\.1\.1.*/127.0.1.1\tragnar/' /etc/hosts
else
    printf '127.0.1.1\tragnar\n' >> /etc/hosts
fi

apt-get update
apt-get install -y git ca-certificates

# A real git clone, so Ragnar's updater works.
rm -rf "/home/$USER_NAME/Ragnar"
git clone --depth 1 --branch "$RAGNAR_REF" "$RAGNAR_REPO_URL" "/home/$USER_NAME/Ragnar"
chown -R "$USER_NAME:$USER_NAME" "/home/$USER_NAME"
[ -f "/home/$USER_NAME/Ragnar/photopainter_display.py" ] \
    || { echo "::error::$RAGNAR_REF of $RAGNAR_REPO_URL has no PhotoPainter support"; exit 1; }

cd "/home/$USER_NAME/Ragnar"
RAGNAR_FORCE_PI=1 RAGNAR_PROFILE=photopainter RAGNAR_INSTALL_ADVANCED=no \
RAGNAR_INSTALL_PISUGAR=n RAGNAR_REBOOT=n \
    bash ./install_ragnar.sh --image-build

# Per-device first-boot finalisation (unique SSH keys and TLS cert, ...).
install -m 0644 scripts/ragnar-firstboot.service /etc/systemd/system/ragnar-firstboot.service
chmod +x scripts/ragnar-firstboot.sh
systemctl enable ragnar-firstboot.service
systemctl enable ragnar.service
STAGE
chmod +x "$ROOT/tmp/ragnar-stage.sh"

say "Installing Ragnar for the PhotoPainter inside the image (${REF})"
set +e
chroot "$ROOT" /usr/bin/env RAGNAR_REF="$REF" RAGNAR_REPO_URL="$REPO_URL" /tmp/ragnar-stage.sh \
    2>&1 | tee "$OUT/install.log"
STATUS="${PIPESTATUS[0]}"
set -e
[ "$STATUS" = 0 ] || fail "the install inside the image failed (see install.log)"

# ── 3. The board's buses and Wi-Fi country ───────────────────────────────────
CFG="$ROOT/boot/firmware/config.txt"
for p in spi i2c_arm; do
    if ! grep -qE "^[[:space:]]*dtparam=([^#]*,)?${p}=on([,[:space:]]|$)" "$CFG"; then
        printf '\n[all]\n# PhotoPainter: panel on SPI, battery monitor and clock on I2C\ndtparam=%s=on\n' "$p" >> "$CFG"
    fi
done
grep -qx 'i2c-dev' "$ROOT/etc/modules" 2>/dev/null || echo 'i2c-dev' >> "$ROOT/etc/modules"
CMDLINE="$ROOT/boot/firmware/cmdline.txt"
if ! grep -q 'cfg80211.ieee80211_regdom=' "$CMDLINE"; then
    sed -i "1 s/\$/ cfg80211.ieee80211_regdom=${WIFI_COUNTRY}/" "$CMDLINE"
fi

# ── 4. Checks: the image must come up on the PhotoPainter ────────────────────
say "Checking the result"
UNIT="$ROOT/etc/systemd/system/ragnar.service"
check() { if eval "$2"; then echo "    ok   $1"; else echo "::error::check failed: $1"; FAILED=1; fi; }
FAILED=0
check "ragnar.service runs Ragnar.py" "grep -q 'Ragnar.py' '$UNIT' && ! grep -q 'RAGNAR_HEADLESS=1' '$UNIT'"
check "ragnar.service is enabled" "[ -L '$ROOT/etc/systemd/system/multi-user.target.wants/ragnar.service' ]"
check "first-boot finaliser is enabled" "[ -L '$ROOT/etc/systemd/system/multi-user.target.wants/ragnar-firstboot.service' ]"
check "30 s stop and panel power-off" "grep -q '^TimeoutStopSec=30' '$UNIT' && grep -q 'photopainter_display.py --power-off' '$UNIT'"
check "SPI and I2C on" "grep -qE '^dtparam=([^#]*,)?spi=on' '$CFG' && grep -qE '^dtparam=([^#]*,)?i2c_arm=on' '$CFG'"
check "display set to epd7in3e" "grep -qE '\"epd_type\": *\"epd7in3e\"' '$ROOT/home/ragnar/Ragnar/config/shared_config.json' '$ROOT/home/ragnar/Ragnar/shared.py'"
check "panel libraries import" "chroot '$ROOT' python3 -c 'import spidev, gpiozero, lgpio, numpy, PIL'"
check "a frame renders" "chroot '$ROOT' /usr/bin/env RAGNAR_EPD_MOCK=1 python3 /home/ragnar/Ragnar/scripts/photopainter_preview.py --only dashboard --out /tmp/pp-check >/dev/null 2>&1 && [ -s '$ROOT/tmp/pp-check/dashboard.png' ]"
check "login ragnar exists" "chroot '$ROOT' id ragnar >/dev/null"
[ -s "$ROOT/tmp/pp-check/dashboard.png" ] && cp "$ROOT/tmp/pp-check/dashboard.png" "$OUT/check-dashboard.png"
git -C "$ROOT/home/ragnar/Ragnar" log -1 --format='RAGNAR_COMMIT=%H %s' >> "$OUT/build-info.txt" 2>/dev/null || true
[ "$FAILED" = 0 ] || fail "the image did not pass its checks"

# ── 5. Make it the same for every card, then pack it ─────────────────────────
say "Cleaning up"
rm -rf "$ROOT/tmp/ragnar-stage.sh" "$ROOT/tmp/pp-check" "$ROOT/usr/sbin/policy-rc.d"
chroot "$ROOT" apt-get clean
rm -rf "$ROOT"/var/lib/apt/lists/* "$ROOT"/root/.cache "$ROOT"/home/ragnar/.cache
rm -f "$ROOT"/etc/ssh/ssh_host_*
: > "$ROOT/etc/machine-id"
rm -f "$ROOT/var/lib/dbus/machine-id"
rm -f "$ROOT/home/ragnar/Ragnar/certs/ragnar.key" "$ROOT/home/ragnar/Ragnar/certs/ragnar.crt"
rm -f "$ROOT/etc/resolv.conf"
[ -e "$ROOT/etc/resolv.conf.ragnar-build" ] || [ -L "$ROOT/etc/resolv.conf.ragnar-build" ] \
    && mv "$ROOT/etc/resolv.conf.ragnar-build" "$ROOT/etc/resolv.conf"

df -h "$ROOT" | tail -1 | tee -a "$OUT/build-info.txt"
cleanup
trap - EXIT
LOOP="$(losetup -fP --show "$IMG")"
e2fsck -fy "${LOOP}p2" || [ $? -le 1 ]
command -v zerofree >/dev/null && zerofree "${LOOP}p2"
losetup -d "$LOOP"; LOOP=""

say "Compressing"
xz -T0 -6 -c "$IMG" > "$OUT/$IMAGE_NAME.img.xz"
rm -f "$IMG"
( cd "$OUT" && sha256sum "$IMAGE_NAME.img.xz" > "$IMAGE_NAME.img.xz.sha256" )
ls -l "$OUT"
say "Done: $OUT/$IMAGE_NAME.img.xz"
