# MarkyDeck Roadmap

Goal: **One clean ISO re-install brings up a Steam Deck (LCD `Jupiter` or OLED `Galileo`) as a secure, voice-first Omarchy + Gaming Mode AI workstation—fully configured from a drop-in personal config file (`markydeck.toml` / CIDATA) with zero ISO rebuilds.**

> Forked from [`villenull/Pizzarchy`](https://github.com/villenull/Pizzarchy) — full credit to `villenull` and the [Omarchy](https://omarchy.org) team.

---

## Completed Foundation (Live & Verified on 1st-Gen LCD `Jupiter`)

- [x] **LCD (`Jupiter`) + OLED (`Galileo`) installer support** — widened wipe gates; captured real `Jupiter` DMI, `acp5x` audio, and `platform-LNXPWRBN:00` / `platform-PNP0C0C:00` / `platform-i8042-serio-0` power-button nodes.
- [x] **Real-hardware & rolling-Arch fixes** — 1 MiB NVMe/SD alignment in `omarchy-deck-early`, `archinstall` API compatibility (`sanity_check`, `_prepare_fs_type`), upstream PR #14 (interactive/microSD cidata gate + persistent logging), upstream Issue #16 (`IgnorePkg = gamescope` in `/etc/pacman.conf` + `10-valve-repos.hook`).
- [x] **Hosted CI & Fastly-CDN Releases** — parallelized `shellcheck` + unit tests (~2x faster), working `ubuntu-latest` ISO build (~18 min), split-part GitHub Releases with commit-SHA naming (`markydeck-<date>-<sha>-x86_64.iso`, ~3–4 min download), biweekly scheduled builds (1st & 15th).
- [x] **Prototyped live on `markydeck`:**
  - Persistent 1 TB microSD automount (`/run/media/mmcblk0p1`) + Steam `libraryfolders.vdf` auto-registration.
  - Tailscale + Tailscale SSH (`tag:markydeck`, verified from `nm1p`).
  - Offline **Parakeet TDT 0.6B v3 int8** voice daemon (`markydeck-voice.service`, ~474ms CPU inference) on **`☰` (Start)** (hold = PTT, triple-tap = latched dictation) with native Omarchy top-bar state (`$XDG_RUNTIME_DIR/voxtype/state`).
  - Back paddles: **`R4`** instant screenshot (`~/Screenshots/deck-YYYYMMDD-HHMMSS.png` + `~/Screenshots/latest.png` + clipboard) and **`R5`** floating MarkyDeck Controls cheat sheet.
  - AI workstation app stack: `agy` (default OS agent), `pi`, `grok`, `herdr` (CLI + GPUI Desktop + Core), `codium`, `zulip`, `firefox`.

---

## Phase 1 — Bake Live Prototypes into `MarkyDeck` Package & Repo *(Complete)*

Move everything we validated live on `markydeck` into `src/` so every fresh install gets it automatically:

1. **LCD (`Jupiter`) power-button & audio support in `src/deck-session.sh`**
   - Accept both `Galileo` and `Jupiter` in `stage_power_button`; untag both `acpi-*` and `platform-*` ACPI power-button paths while verifying `platform-i8042-serio-0`.
   - Recognize `acp5x` (`Valve-Jupiter-1`) alongside OLED's `sof-nau8821-max`.
2. **Default persistent microSD automount + Steam library registration**
   - Ship a systemd/udev automount rule for `/dev/mmcblk0p1` → `/run/media/mmcblk0p1` (default ON, toggleable in `markydeck.toml` / TUI).
   - Auto-register existing microSD `steamapps/` in Steam's `libraryfolders.vdf` at first boot.
3. **Ship `markydeck-voice` (Parakeet v3), `markydeck-screenshot`, and `markydeck-cheatsheet`**
   - Package daemon, CLI helper, systemd user unit, Hyprland `o.window("^markydeck-cheatsheet$", ...)` rule, and `deck-input-mapper` bindings (`☰` voice, `R4` screenshot with 0.5s debounce, `R5` cheat sheet).
   - Optional model fetch at install time (or first-use download) so the ISO stays under 7 GB.
4. **Curated App Bundles**
   - Define selectable app profiles (e.g., `ai-agents`: `agy`, `pi`, `grok`, `herdr`; `dev`: `vscodium`, `uv`; `comms`: `zulip`; `browsers`: `firefox`, optional `ladybird`), selectable in `markydeck.toml` and the TUI.

---

## Phase 2 — Autonomous Provisioning (`markydeck.toml` / CIDATA) *(Complete)*

Zero-ISO-rebuild, agent-friendly installation inspired by Raspberry Pi Imager + cloud-init:

1. **Single drop-in config file:** Read `markydeck.toml` directly from the Ventoy ExFAT partition (right beside the `.iso`) **or** a `CIDATA` volume.
2. **Supported keys** (sanitized `markydeck.example.toml` in this repo):
   - Identity & disk: `target_disk` (`nvme` / `microsd`), `username`, `password_hash`, `hostname`, `timezone`, `keymap`
   - Network & access: `wifi_ssid` + `wifi_psk` (seeds `/var/lib/iwd/<ssid>.psk`), `ssh_authorized_keys`, `enable_ssh`, `tailscale_authkey`, `tailscale_ssh`
   - Security: `luks_enabled` (default `true`), `luks_tpm2_pin`, `luks_recovery_passphrase`
   - Options: `preinstalls` (default `true`), `gaming` (default `true`), `microsd_automount` (default `true`), `default_agent` (e.g. `agy`), `apps` / `bundles`
3. **Private personal config separation:**
   - Keep your personal template in a **private repo** (e.g. `markydeck-config` on home McGit/Gitea) with **zero plaintext secrets**.
   - A small `render-cidata.sh` script pulls secrets (Wi-Fi PSK, LUKS PIN/recovery key, Tailscale authkey) from **1Password (`op read`)** and writes the ready-to-boot `markydeck.toml` directly to `/Volumes/Ventoy/`.

---

## Phase 3 — LUKS2 + TPM2 + Android-Style Touch PIN Pad *(Complete)*

"Type your PIN once at cold boot → autologin, type again on wake/screensaver":

1. **LUKS2 + TPM2-with-PIN (`systemd-cryptenroll --tpm2-device=auto --tpm2-with-pin=yes`)**
   - Enabled by default (opt-out available in TUI / `markydeck.toml`).
   - Hardware TPM 2.0 (`MSFT0101:00`) enforces dictionary-attack lockout against brute force; long recovery passphrase stored in 1Password.
   - SDDM autologin stays enabled *after* LUKS unlock so you only enter the PIN once at cold boot.
2. **Big Android-style 3×4 Touchscreen PIN Pad in Initramfs**
   - Integrate `unl0kr` (or a tiny static DRM/framebuffer + `evdev` touch/D-pad keypad) into the initramfs wired to `systemd-ask-password`.
3. **Matching Big 3×4 Touch PIN Lock Screen on Wake/Idle**
   - Custom Quickshell QML / Wayland layer-shell numeric PIN pad for Desktop Mode sleep/wake/screensaver (large touch targets + haptic feedback).

---

## Phase 4 — Unified TUI Installer & Handheld Control Layer

1. **Replace `deck-form.sh` (`gum` bash wrapper) with a clean single-app TUI** (Go/Bubbletea or Python/Textual):
   - Persistent step breadcrumbs (`Drive → Wi-Fi → Options → Apps → Security → Account → Review → Install`).
   - **Pre-Install Review & Confirm screen for `markydeck.toml`:** displays all loaded settings/defaults with credentials redacted (`LUKS2: enabled`, target disk, Wi-Fi SSID, Tailscale key loaded, Gaming Mode, bundles) and lets you inspect, edit, or confirm before wiping (with optional `auto_confirm = true` for headless installs).
   - Non-flickering live progress header (phase, %, MB/s, ETA) + **live scrolling log pane in the bottom third of the screen** (tailing `/var/log/omarchy-install.log` so you always see Linux activity in real time instead of a black-box progress bar).
   - Eliminates duplicate disk prompts and confusing masked confirmation screens.
2. **OS-Level Voice Commands (Intent Router)**
   - Dedicated shortcut (e.g., `Select (⧉)` hold or `STEAM + ☰`, separate from `☰` text dictation) that routes offline Parakeet TDT v3 transcripts to OS/Hyprland actions instead of typing into the active text field.
   - Example commands: *"open pi"*, *"switch to zulip"*, *"workspace 2"*, *"take screenshot"*, *"maximize window"*, *"next window"*, *"lock screen"*, *"gaming mode"*.
   - Fast deterministic matcher first (sub-50ms) with optional local-LLM fallback for fuzzy/natural-language commands, plus a brief toast confirmation of the executed action.
3. **Game-style Radial / Command Palette (Desktop Mode)**
   - Thumbstick/touch radial menu for 1-tap common actions (new terminal, split pane, screenshot, voice latch, switch workspace, return to Gaming Mode) without ever needing the OSK.
4. **Android-Style Touchscreen Text Selection & Copy/Paste**
   - Long-press word selection, draggable selection handles, and a floating touch Copy / Paste / Clipboard-history (`omarchy.clipboard`) action pill across terminals and Wayland apps so selecting and copying text on the touchscreen feels native like Android/iOS.
5. **CI / Upstream Pinning**
   - Optional Arch Linux Archive (`archive.archlinux.org/repos/YYYY/MM/DD`) 14-day delay pin for supply-chain stability alongside biweekly automated builds.
