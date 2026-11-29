#!/usr/bin/env bash
# Unit tests for MarkyDeck Phase 2 autonomous provisioning (markydeck.toml).
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
APPLY="$REPO_ROOT/iso/overlay/configs/airootfs/usr/local/bin/markydeck-toml-apply"
EXAMPLE="$REPO_ROOT/markydeck.example.toml"

pass() { printf 'ok - %s\n' "$1"; }
fail() { printf 'not ok - %s\n' "$1"; [[ -n ${2:-} ]] && printf '%s\n' "$2" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

[[ -x $APPLY ]] || fail "markydeck-toml-apply exists and is executable"
[[ -f $EXAMPLE ]] || fail "markydeck.example.toml exists"
python3 -m py_compile "$APPLY" || fail "markydeck-toml-apply compiles cleanly"
python3 -c 'import pathlib, sys, tomllib; tomllib.loads(pathlib.Path(sys.argv[1]).read_text())' "$EXAMPLE" \
  || fail "markydeck.example.toml parses as valid TOML"
pass "markydeck-toml-apply and markydeck.example.toml parse cleanly"

# --- Case 1: Full LUKS2 + Wi-Fi + SSH + Tailscale on real 256 GB Deck NVMe ---
cat >"$work/full.toml" <<'EOF'
[identity]
username = "nick"
password_hash = "$6$salt$testhashvalue"
full_name = "Nick McC"
email = "nick@example.com"
hostname = "markydeck"
timezone = "America/Chicago"
keymap = "us"

[disk]
target = "/dev/nvme0n1"

[network]
wifi_ssid = "HomeWiFi"
wifi_psk = "supersecretpsk"

[access]
enable_ssh = true
ssh_authorized_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey nick@nm1p"]
tailscale_authkey = "example-tailscale-authkey-placeholder"
tailscale_ssh = true

[security]
luks_enabled = true
luks_passphrase = "long-recovery-passphrase"
luks_tpm2_pin = "123456"

[markydeck]
preinstalls = true
gaming = true
microsd_automount = true
voice_enabled = true
default_agent = "agy"
bundles = ["ai-agents", "dev"]
EOF

dest1="$work/dest1"
iwd1="$work/iwd1"
# Real 1st-gen Steam Deck 256 GB NVMe byte size (not 1 MiB divisible!)
"$APPLY" "$work/full.toml" --dest "$dest1" --iwd-dir "$iwd1" --disk-bytes 256060514304

jq empty "$dest1/user_configuration.json" || fail "user_configuration.json is valid JSON"
jq empty "$dest1/user_credentials.json" || fail "user_credentials.json is valid JSON"
jq empty "$dest1/markydeck-postinstall.json" || fail "markydeck-postinstall.json is valid JSON"

root_size=$(jq '.disk_config.device_modifications[0].partitions[1].size.value' "$dest1/user_configuration.json")
(( root_size % 1048576 == 0 )) || fail "root_size is 1 MiB aligned on real 256 GB NVMe" "root_size=$root_size"
pass "real 256 GB NVMe root partition is 1 MiB aligned ($root_size bytes)"

enc_type=$(jq -r '.disk_config.disk_encryption.encryption_type' "$dest1/user_configuration.json")
enc_part=$(jq -r '.disk_config.disk_encryption.partitions[0]' "$dest1/user_configuration.json")
root_obj=$(jq -r '.disk_config.device_modifications[0].partitions[1].obj_id' "$dest1/user_configuration.json")
cred_enc=$(jq -r '.encryption_password' "$dest1/user_credentials.json")
[[ $enc_type == luks && $enc_part == "$root_obj" && $cred_enc == long-recovery-passphrase ]] \
  || fail "LUKS disk_encryption matches root obj_id and credentials"
[[ $(cat "$dest1/user_encrypt_installation.txt") == true ]] || fail "user_encrypt_installation.txt is true"
[[ $(cat "$dest1/preinstalls") == yes && $(cat "$dest1/gaming") == yes ]] || fail "preinstalls and gaming are yes"
grep -qF "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey" "$dest1/authorized_keys" || fail "authorized_keys written"
[[ $(cat "$dest1/tailscale_authkey") == example-tailscale-authkey-placeholder ]] || fail "tailscale_authkey written"
[[ -f "$iwd1/HomeWiFi.psk" ]] || fail "iwd Wi-Fi profile seeded"
grep -qF "Passphrase=supersecretpsk" "$iwd1/HomeWiFi.psk" || fail "iwd profile contains PSK"
[[ $(jq -r '.default_agent' "$dest1/markydeck-postinstall.json") == agy ]] || fail "postinstall captures default_agent"
pass "full LUKS2 + Wi-Fi + SSH + Tailscale + MarkyDeck fields render accurately"

# --- Case 2: Unencrypted microSD + plaintext password + special-char SSID ---
cat >"$work/plain.toml" <<'EOF'
[identity]
username = "deck"
password = "testpassword123"
hostname = "deck-sd"

[disk]
target = "microsd"

[network]
wifi_ssid = "Nick's 5GHz!"
wifi_psk = "psk12345"

[security]
luks_enabled = false

[markydeck]
preinstalls = false
gaming = false
EOF

dest2="$work/dest2"
iwd2="$work/iwd2"
"$APPLY" "$work/plain.toml" --dest "$dest2" --iwd-dir "$iwd2" --disk-bytes $((64 * 1024 * 1024 * 1024))

[[ $(jq -r '.disk_config.device_modifications[0].device' "$dest2/user_configuration.json") == /dev/mmcblk0 ]] \
  || fail "microsd resolves to /dev/mmcblk0"
[[ $(jq 'has("disk_encryption")' "$dest2/user_configuration.json" | cat) == false ]] \
  || fail "unencrypted config omits disk_encryption"
[[ $(jq '.disk_config | has("disk_encryption")' "$dest2/user_configuration.json") == false ]] \
  || fail "disk_config omits disk_encryption when luks_enabled = false"
[[ $(cat "$dest2/user_encrypt_installation.txt") == false ]] || fail "user_encrypt_installation.txt is false"
[[ $(cat "$dest2/preinstalls") == no && $(cat "$dest2/gaming") == no ]] || fail "preinstalls/gaming are no"
hash2=$(jq -r '.users[0].enc_password' "$dest2/user_credentials.json")
# shellcheck disable=SC2016
[[ $hash2 == '$6$'* ]] || fail "plaintext password hashed with SHA-512 crypt" "$hash2"
hex_ssid=$(printf '%s' "Nick's 5GHz!" | od -An -tx1 | tr -d ' \n')
[[ -f "$iwd2/=${hex_ssid}.psk" ]] || fail "special-char SSID hex-encoded for iwd" "$(ls -la "$iwd2")"
pass "unencrypted microSD + plaintext password hash + hex-encoded iwd SSID work"

# --- Case 3: Refuses invalid configs loudly ---
cat >"$work/bad-luks.toml" <<'EOF'
[identity]
username = "nick"
password_hash = "$6$salt$hash"
[security]
luks_enabled = true
EOF

if "$APPLY" "$work/bad-luks.toml" --dest "$work/dest-bad" --iwd-dir none --disk-bytes $((64 * 1024 * 1024 * 1024)) 2>/dev/null; then
  fail "must refuse luks_enabled=true without luks_passphrase or plaintext password"
fi
if "$APPLY" "$work/plain.toml" --dest "$work/dest-tiny" --iwd-dir none --disk-bytes 1000000 2>/dev/null; then
  fail "must refuse target disk smaller than 2 GiB ESP + root"
fi
pass "invalid configs fail loudly"

echo "ALL markydeck.toml provisioning TESTS PASSED"
