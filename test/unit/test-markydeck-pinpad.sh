#!/usr/bin/env bash
# Unit tests for MarkyDeck Phase 3 (LUKS2 + TPM2-with-PIN + touch PIN pad).
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
ENROLL="$REPO_ROOT/src/markydeck/markydeck-luks-tpm2-enroll"
PINPAD_C="$REPO_ROOT/src/markydeck/markydeck-initrd-pinpad.c"
HOOK="$REPO_ROOT/src/markydeck/markydeck-pinpad-hook"
UNIT="$REPO_ROOT/src/markydeck/markydeck-pinpad.service"
PATCH="$REPO_ROOT/src/omarchy-deck-patches/patches/0050-lock-touch-pinpad.patch"
META="$REPO_ROOT/src/omarchy-deck-patches/patches/0050-lock-touch-pinpad.meta"

pass() { printf 'ok - %s\n' "$1"; }
fail() { printf 'not ok - %s\n' "$1"; [[ -n ${2:-} ]] && printf '%s\n' "$2" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

for f in "$ENROLL" "$PINPAD_C" "$HOOK" "$UNIT" "$PATCH" "$META"; do
  [[ -f $f ]] || fail "required Phase 3 asset exists: $f"
done
[[ -x $ENROLL ]] || fail "markydeck-luks-tpm2-enroll is executable"
bash -n "$ENROLL" || fail "markydeck-luks-tpm2-enroll parses"
bash -n "$HOOK" || fail "markydeck-pinpad-hook parses"
pass "all Phase 3 assets exist and parse"

# --- Compile & --demo test if gcc is available (always true on Ubuntu CI) ---
if command -v gcc >/dev/null 2>&1; then
  gcc -O2 -Wall -Wextra -Werror -o "$work/pinpad" "$PINPAD_C" \
    || fail "markydeck-initrd-pinpad.c compiles cleanly with -Werror"
  "$work/pinpad" --demo "$work/demo.ppm" || fail "pinpad --demo renders"
  head -n 2 "$work/demo.ppm" | grep -q "1280 800" || fail "demo PPM is 1280x800"
  pass "markydeck-initrd-pinpad.c compiles with -Werror and renders 1280x800 PPM"
fi

# --- Dry-run test of markydeck-luks-tpm2-enroll against synthetic root ---
root="$work/root"
mkdir -p "$root/usr/share/omarchy-deck" "$root/boot" "$root/etc/default"
cp "$PINPAD_C" "$HOOK" "$UNIT" "$root/usr/share/omarchy-deck/"
cat >"$root/boot/limine.conf" <<'EOF'
/Omarchy
    protocol: linux
    kernel_path: boot():/vmlinuz-linux-omarchy
    cmdline: cryptdevice=UUID=11112222-3333-4444-5555-666677778888:root root=/dev/mapper/root quiet splash
EOF
cat >"$root/etc/default/limine" <<'EOF'
KERNEL_CMDLINE[default]="cryptdevice=UUID=11112222-3333-4444-5555-666677778888:root root=/dev/mapper/root quiet"
EOF

MARKYDECK_ROOT="$root" \
MARKYDECK_TEST_UUID="11112222-3333-4444-5555-666677778888" \
  "$ENROLL" --device /dev/nvme0n1p2 --dry-run >/dev/null

dropin="$root/etc/mkinitcpio.conf.d/zz-markydeck-luks-tpm2.conf"
[[ -f $dropin ]] || fail "mkinitcpio drop-in created"
grep -q "sd-encrypt markydeck-pinpad" "$dropin" || fail "drop-in enables sd-encrypt and markydeck-pinpad"
grep -q "hid-multitouch" "$dropin" || fail "drop-in includes hid-multitouch"
[[ -f "$root/etc/initcpio/install/markydeck-pinpad" ]] || fail "mkinitcpio hook installed"
[[ -f "$root/usr/lib/systemd/system/markydeck-pinpad.service" ]] || fail "systemd pinpad unit installed"

grep -q "rd.luks.name=11112222-3333-4444-5555-666677778888=root" "$root/boot/limine.conf" \
  || fail "limine.conf rewritten to rd.luks.name" "$(cat "$root/boot/limine.conf")"
grep -q "rd.luks.options=11112222-3333-4444-5555-666677778888=tpm2-device=auto" "$root/boot/limine.conf" \
  || fail "limine.conf adds tpm2-device=auto"
grep -q "rd.luks.name=11112222-3333-4444-5555-666677778888=root" "$root/etc/default/limine" \
  || fail "/etc/default/limine rewritten to rd.luks.name"
[[ -f "$root/boot/limine.conf.markydeck.bak" ]] || fail "limine.conf backup saved"
pass "markydeck-luks-tpm2-enroll dry-run installs hook/unit/drop-in and rewrites Limine cleanly"

echo "ALL markydeck Phase 3 pinpad TESTS PASSED"
