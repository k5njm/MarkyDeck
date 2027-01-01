#!/usr/bin/env python3
"""Active-window raw gamepad passthrough for deck-input-mapper.

When a whitelisted Hyprland window (default: beni-deck, open-syndicate,
gamescope) has focus -- or when manually toggled via STEAM+L3 -- raw Steam Deck
sticks, analog triggers, bumpers, D-pad, face buttons, and L4/R4/L5 back
paddles are forwarded at full hardware rate to a dedicated virtual uinput
gamepad ("MarkyDeck Virtual Gamepad") instead of being translated into desktop
keyboard/mouse events.

STEAM (BTN_MODE) chords (STEAM+Y, STEAM+X, STEAM+A, STEAM+B, STEAM+L3,
STEAM+stick), QAM (BTN_BASE), Menu voice PTT (BTN_START), and R5 voice commands
(BTN_GRIPR2) are ALWAYS excluded from passthrough so OS-level shortcuts and
voice controls stay responsive at all times.
"""

from __future__ import annotations

import fnmatch
import json
import os
import pathlib
import socket
import subprocess
import time
from typing import Callable

from evdev import AbsInfo, UInput, ecodes as e

VIRTUAL_GAMEPAD_NAME = "MarkyDeck Virtual Gamepad"

PASSTHROUGH_DEFAULT_CLASSES: tuple[str, ...] = (
    "beni-deck",
    "open-syndicate",
    "gamescope",
)

# Steam Deck grip/back-paddle evdev codes (linux/input-event-codes.h)
BTN_GRIPL = getattr(e, "BTN_GRIPL", 548)    # L4
BTN_GRIPR = getattr(e, "BTN_GRIPR", 549)    # R4
BTN_GRIPL2 = getattr(e, "BTN_GRIPL2", 550)  # L5
BTN_GRIPR2 = getattr(e, "BTN_GRIPR2", 551)  # R5 (reserved for voice-cmd)

PASSTHROUGH_CHORD_PRESS = e.BTN_THUMBL      # STEAM + L3 toggles manual override

# Raw gamepad buttons forwarded during passthrough.
# Deliberately excludes BTN_MODE (STEAM), BTN_BASE (QAM), BTN_START (voice PTT),
# and BTN_GRIPR2 (R5 voice cmd) so mapper chords & voice always work.
PASSTHROUGH_KEYS: frozenset[int] = frozenset({
    e.BTN_SOUTH,
    e.BTN_EAST,
    e.BTN_NORTH,
    e.BTN_WEST,
    e.BTN_TL,
    e.BTN_TR,
    e.BTN_TL2,
    e.BTN_TR2,
    e.BTN_SELECT,
    e.BTN_THUMBL,
    e.BTN_THUMBR,
    e.BTN_DPAD_UP,
    e.BTN_DPAD_DOWN,
    e.BTN_DPAD_LEFT,
    e.BTN_DPAD_RIGHT,
    BTN_GRIPL,
    BTN_GRIPR,
    BTN_GRIPL2,
})

# Steam Deck hid-steam reports analog triggers on ABS_HAT2Y (LT) and ABS_HAT2X (RT).
# Normalize them to standard Linux gamepad ABS_Z (LT) and ABS_RZ (RT) so SDL2,
# Qt/evdev, and native apps see standard triggers immediately.
PASSTHROUGH_AXIS_MAP: dict[int, int] = {
    e.ABS_X: e.ABS_X,
    e.ABS_Y: e.ABS_Y,
    e.ABS_RX: e.ABS_RX,
    e.ABS_RY: e.ABS_RY,
    e.ABS_HAT2Y: e.ABS_Z,
    e.ABS_HAT2X: e.ABS_RZ,
    e.ABS_Z: e.ABS_Z,
    e.ABS_RZ: e.ABS_RZ,
}

VIRTUAL_GAMEPAD_AXES: tuple[tuple[int, AbsInfo], ...] = (
    (e.ABS_X, AbsInfo(value=0, min=-32767, max=32767, fuzz=0, flat=0, resolution=6553)),
    (e.ABS_Y, AbsInfo(value=0, min=-32767, max=32767, fuzz=0, flat=0, resolution=6553)),
    (e.ABS_RX, AbsInfo(value=0, min=-32767, max=32767, fuzz=0, flat=0, resolution=6553)),
    (e.ABS_RY, AbsInfo(value=0, min=-32767, max=32767, fuzz=0, flat=0, resolution=6553)),
    (e.ABS_Z, AbsInfo(value=0, min=0, max=32767, fuzz=0, flat=0, resolution=5461)),
    (e.ABS_RZ, AbsInfo(value=0, min=0, max=32767, fuzz=0, flat=0, resolution=5461)),
)


def default_passthrough_config_path() -> pathlib.Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = pathlib.Path(xdg) if xdg else pathlib.Path.home() / ".config"
    return base / "markydeck" / "passthrough.json"


def load_passthrough_classes(
    path: pathlib.Path | None = None,
    cli_classes: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[str, ...]:
    """Resolve active-window passthrough classes from CLI, env, JSON, or defaults."""
    environ = os.environ if env is None else env
    raw_csv = cli_classes if cli_classes is not None else environ.get("MARKYDECK_PASSTHROUGH_CLASSES")
    if raw_csv is not None and raw_csv.strip():
        items = [tok.strip().lower() for tok in raw_csv.split(",") if tok.strip()]
        if items:
            return tuple(dict.fromkeys(items))

    cfg_path = path if path is not None else default_passthrough_config_path()
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            entries = data.get("classes") if isinstance(data, dict) else data
            if isinstance(entries, list):
                items = [str(x).strip().lower() for x in entries if str(x).strip()]
                if items:
                    return tuple(dict.fromkeys(items))
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    return PASSTHROUGH_DEFAULT_CLASSES


def matches_passthrough_class(window_class: str, classes: tuple[str, ...]) -> bool:
    """True when Hyprland active window class matches any configured passthrough pattern."""
    cls = (window_class or "").strip().lower()
    if not cls:
        return False
    for raw in classes:
        pat = raw.strip().lower()
        if not pat:
            continue
        if cls == pat or cls.endswith("." + pat):
            return True
        if any(ch in pat for ch in "*?[") and fnmatch.fnmatch(cls, pat):
            return True
    return False


def open_virtual_gamepad(uinput_cls=UInput):
    """Create the MarkyDeck virtual uinput gamepad for raw passthrough."""
    caps = {
        e.EV_KEY: sorted(PASSTHROUGH_KEYS),
        e.EV_ABS: list(VIRTUAL_GAMEPAD_AXES),
    }
    return uinput_cls(
        caps,
        name=VIRTUAL_GAMEPAD_NAME,
        vendor=0x28DE,
        product=0x1205,
        version=0x0111,
        bustype=e.BUS_USB,
    )


class GamepadPassthrough:
    """Pure state & forwarding engine for active-window raw gamepad passthrough."""

    def __init__(
        self,
        classes: tuple[str, ...] = PASSTHROUGH_DEFAULT_CLASSES,
        target_ui=None,
    ) -> None:
        self.classes: tuple[str, ...] = tuple(classes)
        self.target_ui = target_ui
        self.window_class: str = ""
        self.manual_override: bool | None = None
        self.held_keys: set[int] = set()
        self.axis_values: dict[int, int] = {}
        self._dirty: bool = False

    @property
    def active(self) -> bool:
        if self.manual_override is not None:
            return self.manual_override
        return matches_passthrough_class(self.window_class, self.classes)

    def set_window_class(self, window_class: str) -> bool:
        """Update focused Hyprland class; clears manual override on window change.
        Returns True if effective active state changed.
        """
        new_cls = (window_class or "").strip()
        prev_active = self.active
        if new_cls != self.window_class:
            self.window_class = new_cls
            self.manual_override = None
        return self.active != prev_active

    def toggle_manual(self) -> bool:
        """Toggle manual passthrough override (fallback chord STEAM+L3)."""
        self.manual_override = not self.active
        return self.active

    def should_forward(
        self, etype: int, code: int, *, mode_held: bool = False, osk_active: bool = False
    ) -> bool:
        if not self.active or mode_held or osk_active:
            return False
        if etype == e.EV_KEY:
            return code in PASSTHROUGH_KEYS
        if etype == e.EV_ABS:
            return code in PASSTHROUGH_AXIS_MAP
        return False

    def forward(self, etype: int, code: int, value: int) -> list[tuple[int, int, int]]:
        emitted: list[tuple[int, int, int]] = []
        if etype == e.EV_KEY and code in PASSTHROUGH_KEYS:
            val = 1 if value else 0
            if val:
                self.held_keys.add(code)
            else:
                self.held_keys.discard(code)
            emitted.append((e.EV_KEY, code, val))
        elif etype == e.EV_ABS and code in PASSTHROUGH_AXIS_MAP:
            mapped = PASSTHROUGH_AXIS_MAP[code]
            self.axis_values[mapped] = value
            emitted.append((e.EV_ABS, mapped, value))

        if emitted:
            self._dirty = True
            if self.target_ui is not None:
                for t, c, v in emitted:
                    self.target_ui.write(t, c, v)
        return emitted

    def sync(self) -> bool:
        if not self._dirty:
            return False
        self._dirty = False
        if self.target_ui is not None:
            self.target_ui.syn()
        return True

    def neutralize(self) -> list[tuple[int, int, int]]:
        """Release all held buttons and zero all non-zero axes immediately."""
        emitted: list[tuple[int, int, int]] = []
        for code in sorted(self.held_keys):
            emitted.append((e.EV_KEY, code, 0))
        self.held_keys.clear()
        for axis in sorted(self.axis_values):
            if self.axis_values[axis] != 0:
                emitted.append((e.EV_ABS, axis, 0))
        self.axis_values.clear()
        self._dirty = False
        if emitted and self.target_ui is not None:
            for t, c, v in emitted:
                self.target_ui.write(t, c, v)
            self.target_ui.syn()
        return emitted


class ActiveWindowWatcher:
    """Event-driven Hyprland active-window class watcher over .socket2.sock."""

    RECONNECT_INTERVAL = 2.0

    def __init__(
        self,
        env_provider: Callable[[], dict[str, str]],
        timeout: float = 0.15,
    ) -> None:
        self._env_provider = env_provider
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._buf: str = ""
        self._next_retry: float = 0.0
        self.active_class: str = ""

    def fileno(self) -> int | None:
        return self._sock.fileno() if self._sock is not None else None

    def next_deadline(self) -> float | None:
        if self._sock is not None:
            return None
        return self._next_retry

    def _query_initial(self, env: dict[str, str]) -> str:
        try:
            res = subprocess.run(
                ["hyprctl", "-j", "activewindow"],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                env=env,
            )
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                if isinstance(data, dict):
                    return str(data.get("class") or "")
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
        return self.active_class

    def ensure_connected(self, now: float) -> bool:
        """Connect to Hyprland event socket if disconnected and retry deadline due.
        Returns True if a new connection was opened.
        """
        if self._sock is not None or now < self._next_retry:
            return False
        env = self._env_provider()
        sig = env.get("HYPRLAND_INSTANCE_SIGNATURE")
        xdg = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        if not sig:
            self._next_retry = now + self.RECONNECT_INTERVAL
            return False
        sock_path = os.path.join(xdg, "hypr", sig, ".socket2.sock")
        if not os.path.exists(sock_path):
            self._next_retry = now + self.RECONNECT_INTERVAL
            return False
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(0.5)
            s.connect(sock_path)
            s.setblocking(False)
            self._sock = s
            self._buf = ""
            self.active_class = self._query_initial(env)
            return True
        except OSError:
            s.close()
            self._next_retry = now + self.RECONNECT_INTERVAL
            return False

    def handle_readable(self, now: float) -> tuple[bool, bool]:
        """Drain pending events from .socket2.sock.
        Returns (class_changed, disconnected).
        """
        if self._sock is None:
            return False, False
        changed = False
        try:
            chunk = self._sock.recv(8192)
        except BlockingIOError:
            return False, False
        except OSError:
            self.close(now)
            return False, True
        if not chunk:
            self.close(now)
            return False, True
        self._buf += chunk.decode("utf-8", errors="replace")
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.startswith("activewindow>>"):
                payload = line[len("activewindow>>"):]
                win_class = payload.split(",", 1)[0].strip()
                if win_class != self.active_class:
                    self.active_class = win_class
                    changed = True
        return changed, False

    def close(self, now: float | None = None) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._buf = ""
        if now is not None:
            self._next_retry = now + self.RECONNECT_INTERVAL
