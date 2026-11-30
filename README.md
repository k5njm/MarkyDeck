# MarkyDeck

**A secure, voice-first Omarchy (Arch + Hyprland) + Valve Gaming Mode OS image for Steam Deck (LCD `Jupiter` & OLED `Galileo`).**

[![Releases](https://img.shields.io/github/v/release/k5njm/MarkyDeck?include_prereleases&label=release&color=B45309)](https://github.com/k5njm/MarkyDeck/releases)
![Steam Deck LCD + OLED](https://img.shields.io/badge/Steam%20Deck-LCD%20%2B%20OLED-1A9FFF?logo=steamdeck&logoColor=white)
![Controller-only install](https://img.shields.io/badge/install-controller%20only-17A673)
[![MIT license](https://img.shields.io/badge/license-MIT-2EA44F)](LICENSE)

> Forked from [`villenull/Pizzarchy`](https://github.com/villenull/Pizzarchy) — full credit to `villenull` and the [Omarchy](https://omarchy.org) team.

[Roadmap](docs/MARKYDECK-ROADMAP.md) · [Requirements](#what-you-need) · [Install](#install) · [Autonomous Provisioning](#autonomous-provisioning-markydecktoml) · [Controls](#desktop-mode-controls) · [Voice](#offline-voice-dictation--os-commands) · [Recovery](#recovery)

![Omarchy desktop running on a Steam Deck](docs/images/hero-desktop.png)

MarkyDeck boots straight into **Valve's SteamOS Gaming Mode** just like a stock Steam Deck, with short-press power-button sleep/wake and full Steam library support. Switching to **Desktop Mode** drops you into a full **[Omarchy](https://omarchy.org) (Arch + Hyprland)** workstation engineered for handheld use without a keyboard: offline voice dictation, spoken OS commands, controller-driven window & clipboard management, an on-screen keyboard with haptics, and LUKS2 + TPM 2.0 full-disk encryption with Android-style touch PIN pads.

---

## Key Features

- **Steam Deck LCD (`Jupiter`) & OLED (`Galileo`) support:** Hardware-verified on 1st-gen LCD (`Jupiter`) and OLED (`Galileo`), including `acp5x` and `sof-nau8821-max` audio DSP, power-button sleep/wake, and deep-suspend controller resume protection.
- **Gaming Mode + Omarchy Desktop Mode:** Limine bootloader with `linux-omarchy`, Valve's `jupiter-staging/gamescope` protected via `IgnorePkg = gamescope` so `pacman -Syu` and `omarchy update` never break Gaming Mode, and one-tap return to Gaming Mode from the Omarchy menu (`QAM ⋯`).
- **Controller-only install & autonomous `markydeck.toml` provisioning:** Install interactively using only Deck controls, or drop a [`markydeck.toml`](markydeck.example.toml) onto your Ventoy USB drive (or `CIDATA` volume) for a zero-prompt, repeatable install with zero ISO rebuilds.
- **LUKS2 + TPM 2.0 + Touch PIN Pads:** Hardware TPM 2.0 enrollment (`systemd-cryptenroll --tpm2-with-pin=yes`) paired with a zero-dependency C framebuffer 3×4 touch PIN pad in initramfs and a matching Quickshell touch PIN lock screen on wake/idle.
- **100% Offline Voice Dictation & OS Voice Commands:** Powered by NVIDIA Parakeet TDT 0.6B v3 (int8 via `sherpa-onnx`, ~475ms on CPU). Hold `☰` to dictate text anywhere, or hold `R5` to pull up the live command sheet and speak OS commands (workspaces, window control, dynamic fuzzy `.desktop` app launching, reminders, clipboard, and user aliases).
- **Persistent microSD automount & curated app bundles:** Automatic `/run/media/mmcblk0p1` mount with Steam `libraryfolders.vdf` registration, plus `markydeck-apps` bundles (`ai-agents`, `dev`, `comms`, `browsers`, `voice`).

---

## What You Need

| Requirement | Notes |
| --- | --- |
| **Steam Deck (LCD or OLED)** | Verified on 1st-gen LCD (`Jupiter`) and OLED (`Galileo`). Non-Deck machines and USB target disks are blocked by installer safety gates. |
| **USB drive (8 GB+)** | [Ventoy](https://www.ventoy.net) is the tested path — copy the `.iso` (and optional `markydeck.toml`) straight onto the Ventoy partition. |
| **Internet connection** | Required if installing Steam / Gaming Mode (Steam is downloaded from Valve during setup rather than redistributed). |
| **~15–20 minutes** | And a Deck you are ready to wipe. |

> **Warning:** MarkyDeck replaces the internal drive (or selected microSD target) — it is not dual-boot. Back up anything not on Steam Cloud. Returning to stock SteamOS uses Valve's official Steam Deck Recovery Image (see [Recovery](#recovery)).

---

## Install

1. **Download the latest release ISO** from **[GitHub Releases](https://github.com/k5njm/MarkyDeck/releases)** (biweekly automated builds + release tags, distributed as split parts over Fastly CDN with SHA-256 verification). Follow the release notes to join and verify the `.iso`.
2. **Copy to a Ventoy USB stick** (and optionally place a rendered `markydeck.toml` right beside the `.iso` for unattended provisioning).
3. **Boot the USB drive:** Power off, hold **Volume Down + Power** until the boot menu appears, and select the USB stick.
4. **Install:** Follow the controller-driven prompts (or let `markydeck.toml` run automatically). When finished, the Deck reboots into Gaming Mode (unlocking via the initramfs touch PIN pad if LUKS2 is enabled).

---

## Autonomous Provisioning (`markydeck.toml`)

See [`markydeck.example.toml`](markydeck.example.toml) for all supported keys:

- **Identity & disk:** `target` (`nvme` / `microsd`), `username`, `password_hash`, `hostname`, `timezone`, `keymap`, `locale`
- **Network & remote access:** `wifi_ssid` / `wifi_psk` (pre-seeds `/var/lib/iwd/`), `enable_ssh`, `ssh_authorized_keys`, `tailscale_authkey`, `tailscale_ssh`
- **Security:** `luks_enabled`, `luks_passphrase`, `luks_tpm2_pin`
- **MarkyDeck options:** `preinstalls`, `gaming`, `microsd_automount`, `voice_enabled`, `default_agent`, `bundles`

Keep personal secrets out of public repos — render your personal template (e.g., via 1Password `op read`) directly to your Ventoy partition right before installing.

---

## Desktop Mode Controls

Press **`R5`** (quick tap) anytime in Desktop Mode to pin/toggle the floating cheat sheet.

### Voice & Back Paddles

| Control | Action |
| --- | --- |
| **`☰` (Start) Hold** | Push-to-Talk offline voice dictation (types into focused app) |
| **`☰` (Start) Triple-tap** | Toggle hands-free latched voice dictation |
| **`R5` Hold** | Open live command overlay + **OS Voice Command Mode** (release to execute) |
| **`R5` Quick tap** | Pin / close the floating Controls & Voice Commands cheat sheet |
| **`R4`** | Instant screenshot → `~/Screenshots/latest.png` + clipboard |
| **`L4`** | Maximize / zoom active window |
| **`L5`** | Cycle focus to next window |

### Menus, Apps & Clipboard

| Control | Action |
| --- | --- |
| **`STEAM` (tap)** | Omarchy Apps launcher |
| **`QAM` (`⋯`)** | Omarchy Menu (themes, settings, **Return to Gaming Mode**) |
| **`STEAM + X`** | On-Screen Keyboard (dual trackpads + triggers with haptics) |
| **`STEAM + B`** | Default terminal |
| **`STEAM + A`** | Default web browser |
| **`STEAM + Y`** | Close focused window |
| **`STEAM + L1`** | Universal Copy (`Ctrl+Shift+C` in terminals, `Ctrl+C` elsewhere) |
| **`STEAM + R1`** | Universal Paste (`Ctrl+Shift+V` in terminals, `Ctrl+V` elsewhere) |
| **`STEAM + ⧉` (Select)** | Omarchy Clipboard History (tap/Enter auto-pastes) |

### Navigation & Hardware

| Control | Action |
| --- | --- |
| **Right Trackpad** | Mouse pointer |
| **`R2` / `L2`** | Left click / Right click |
| **D-Pad / Left Stick** | Arrow keys |
| **`A` / `B` / `X` / `Y`** | Enter / Esc / Backspace / Space |
| **`L1` / `R1`** | Page Up / Page Down |
| **`STEAM + Right Stick ↔`** | Switch workspace (`1–5`) |
| **`STEAM + Left Stick ↕`** | Screen brightness (hold to ramp) |
| **Power Button** | Sleep / wake (with automatic `hid_steam` lizard-mode resume hook) |

---

## Offline Voice Dictation & OS Commands

Both dictation (`☰`) and OS commands (`R5`) share one offline **Parakeet TDT 0.6B v3 int8** daemon (`markydeck-voice.service`) with zero cloud calls.

- **OS Voice Commands (`markydeck-voice-router`):** Deterministic sub-10ms matching with no LLM latency:
  - **Workspaces & windows:** *"workspace 1–5"*, *"next/previous workspace"*, *"move window to 3"*, *"maximize"*, *"fullscreen"*, *"next window"*, *"split"*, *"float"*, *"close window"*
  - **Apps (focus if open, or launch):** *"firefox"*, *"zulip"*, *"herdr"*, *"code"*, *"terminal"*, *"files"*, *"apps"*, *"menu"*, *"emojis"*, *"screensaver"*, plus **dynamic fuzzy `.desktop` discovery** for any installed app (*"open `<app>`"*)
  - **Clipboard & capture:** *"copy"*, *"paste"*, *"clipboard"*, *"screenshot"*
  - **System & reminders:** *"night light"*, *"brighter/dimmer"*, *"volume up/down/mute"*, *"remind me in 15 minutes `<msg>`"* (or *"remind me to `<msg>` in 15 minutes"*), *"lock screen"*, *"sleep"*, *"gaming mode"*, *"cancel"*
- **Personal voice aliases:** Add custom spoken shortcuts or URLs in `~/.config/markydeck/voice-aliases.json` (never committed to the repo).
- **Transcript audit log:** Every `R5` attempt logs locally to `~/.local/state/markydeck/voice-commands.jsonl`. Run `markydeck-voice-router --audit` to review hit rate and recent misses.

---

## Building It Yourself

Requires Docker and ~20–40 minutes (or trigger the hosted GitHub Actions workflow `.github/workflows/ci.yml`):

```bash
git clone --recursive https://github.com/k5njm/MarkyDeck
cd MarkyDeck
iso/bin/build
```

---

## Repository Layout

| Path | Purpose |
| --- | --- |
| `src/` | Shipped to the Deck — session layer (`deck-session.sh`), input mapper & OSK (`deck-input-mapper.py`), MarkyDeck tools (`src/markydeck/`), and runtime patches |
| `iso/` | ISO build entrypoint (`iso/bin/build`), upstream Omarchy submodule, overlay, `markydeck-toml-apply`, and `omarchy-deck` `PKGBUILD` |
| `test/unit/` | Fast lint & unit suites (run in CI on every push) |
| `test/vm/` | Automated QEMU install & boot-chain suites |
| `tools/` | Dev-machine helpers (never shipped) |
| `docs/` | Roadmap (`docs/MARKYDECK-ROADMAP.md`), recovery guide, design docs, and engineering findings |

---

## Reporting a Bug

Open an issue and include your per-step install record if relevant:

```bash
cat /var/log/omarchy-deck-install.json
```

---

## Recovery

To return to stock SteamOS, flash **Valve's official Steam Deck Recovery Image** — see [`docs/RECOVERY.md`](docs/RECOVERY.md) for step-by-step instructions.

---

## License & Attribution

**An independent project. Not affiliated with, endorsed by, or supported by Valve or Omarchy/Basecamp.** "Steam Deck" and "Omarchy" are used descriptively.

Forked from [`villenull/Pizzarchy`](https://github.com/villenull/Pizzarchy). MIT License — see [LICENSE](LICENSE). Omarchy, `linux-omarchy`, SteamOS, `gamescope`, and Valve firmware packages remain under their respective licenses.
