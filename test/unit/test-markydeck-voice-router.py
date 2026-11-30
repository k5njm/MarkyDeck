#!/usr/bin/env python3
"""Unit tests for src/markydeck/markydeck-voice-router."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ROUTER = REPO_ROOT / "src" / "markydeck" / "markydeck-voice-router"

FAILURES = 0


def run_router(transcript: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(ROUTER), "--dry-run", transcript],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


def check(name: str, got, want) -> None:
    global FAILURES
    if got == want:
        print(f"ok   {name}")
    else:
        FAILURES += 1
        print(f"FAIL {name}: got {got!r}, want {want!r}")


# Workspaces (digits and spoken homophones)
for phrase, ws in [
    ("Workspace 2.", "2"),
    ("switch to workspace three", "3"),
    ("go to workspace to", "2"),
    ("workspace for", "4"),
    ("desktop 5", "5"),
]:
    rc, data = run_router(phrase)
    check(f"{phrase!r} -> workspace {ws}",
          (rc, data["matched"], data["argv"]),
          (0, True, ["hyprctl", "dispatch", f'hl.dsp.focus({{ workspace = "{ws}" }})']))

rc, data = run_router("move window to workspace 3")
check("move window to workspace 3",
      (rc, data["argv"]),
      (0, ["hyprctl", "dispatch", 'hl.dsp.window.move({ workspace = "3", follow = true })']))

rc, data = run_router("next workspace")
check("next workspace", (rc, data["argv"]), (0, ["hyprctl", "dispatch", 'hl.dsp.focus({ workspace = "m+1" })']))

rc, data = run_router("previous workspace")
check("previous workspace", (rc, data["argv"]), (0, ["hyprctl", "dispatch", 'hl.dsp.focus({ workspace = "m-1" })']))

# Window actions
for phrase, expr in [
    ("maximize", 'hl.dsp.window.fullscreen({ mode = "maximized" })'),
    ("fullscreen", 'hl.dsp.window.fullscreen({ mode = "fullscreen" })'),
    ("next window", "hl.dsp.window.cycle_next()"),
    ("toggle split", 'hl.dsp.layout("togglesplit")'),
    ("float window", 'hl.dsp.window.float({ action = "toggle" })'),
    ("close window", "hl.dsp.window.close()"),
]:
    rc, data = run_router(phrase)
    check(f"window action {phrase!r}", (rc, data["argv"]), (0, ["hyprctl", "dispatch", expr]))

# Apps & menus
for phrase, expected_head in [
    ("open firefox", "omarchy-launch-or-focus"),
    ("switch to zulip", "omarchy-launch-or-focus"),
    ("herdr", "omarchy-launch-or-focus"),
    ("vs code", "omarchy-launch-or-focus"),
    ("open terminal", "omarchy-launch-terminal"),
    ("apps menu", "omarchy-menu"),
    ("omarchy menu", "omarchy-menu"),
    ("clipboard history", "omarchy-menu-clipboard"),
    ("night light", "omarchy-toggle-nightlight"),
    ("brighter", "omarchy-brightness-display"),
    ("volume up", "wpctl"),
    ("mute", "wpctl"),
]:
    rc, data = run_router(phrase)
    check(f"app/system {phrase!r}", (rc, data["matched"], data["argv"][0]), (0, True, expected_head))

# Clipboard & screenshot helpers
rc, data = run_router("copy that")
check("copy uses markydeck-clipboard copy",
      (rc, data["argv"][-1], "markydeck-clipboard" in data["argv"][0]), (0, "copy", True))

rc, data = run_router("paste")
check("paste uses markydeck-clipboard paste",
      (rc, data["argv"][-1], "markydeck-clipboard" in data["argv"][0]), (0, "paste", True))

rc, data = run_router("take a screenshot")
check("screenshot uses markydeck-screenshot",
      (rc, "markydeck-screenshot" in data["argv"][0]), (0, True))

# Reminders
rc, data = run_router("Remind me in 15 minutes to check laundry.")
check("reminder parses minutes and message",
      (rc, data["argv"]), (0, ["omarchy-reminder", "15", "Check laundry"]))

rc, data = run_router("remind me in two hours stand up")
check("reminder converts spoken hours to minutes",
      (rc, data["argv"]), (0, ["omarchy-reminder", "120", "Stand up"]))

# Cancel & guarded actions
rc, data = run_router("never mind")
check("cancel matches with empty argv", (rc, data["matched"], data["cancel"], data["argv"]), (0, True, True, []))

for phrase, expected_argv in [
    ("lock screen", ["omarchy", "system", "lock"]),
    ("go to sleep", ["systemctl", "suspend"]),
    ("gaming mode", ["/usr/bin/steamos-session-select", "gamescope"]),
]:
    rc, data = run_router(phrase)
    check(f"guarded command {phrase!r}", (rc, data["argv"]), (0, expected_argv))

# Safety: ambient chatter / partial fragments must NEVER trigger commands
for chatter in [
    "",
    "hello world",
    "close",
    "lock",
    "workspace 9",
    "I think we should close the deal later",
    "gaming is fun",
]:
    rc, data = run_router(chatter)
    check(f"chatter rejected: {chatter!r}", (rc, data["matched"], data["argv"]), (1, False, []))

# Logging & --audit (uses isolated temp file via MARKYDECK_VOICE_LOG)
import os as _os  # noqa: E402
import tempfile as _tempfile  # noqa: E402

with _tempfile.TemporaryDirectory() as _td:
    _log = pathlib.Path(_td) / "voice-commands.jsonl"
    _env = _os.environ.copy()
    _env["MARKYDECK_VOICE_LOG"] = str(_log)
    # Use cancel (matched, no external process) and an unmatched phrase (miss)
    _p1 = subprocess.run([sys.executable, str(ROUTER), "Never mind."], env=_env, capture_output=True, text=True, check=False)
    _p2 = subprocess.run([sys.executable, str(ROUTER), "open zoo lip"], env=_env, capture_output=True, text=True, check=False)
    check("cancel run exits 0 and logs matched entry", _p1.returncode, 0)
    check("miss run exits 1 and logs unmatched entry", _p2.returncode, 1)
    _lines = [json.loads(line) for line in _log.read_text(encoding="utf-8").splitlines()]
    check("two JSONL entries recorded", len(_lines), 2)
    check("first entry records match metadata",
          (_lines[0]["transcript"], _lines[0]["matched"], _lines[0]["label"]),
          ("Never mind.", True, "Cancelled"))
    check("second entry records raw+normalized miss",
          (_lines[1]["transcript"], _lines[1]["normalized"], _lines[1]["matched"], _lines[1]["label"]),
          ("open zoo lip", "open zoo lip", False, None))
    _audit = subprocess.run([sys.executable, str(ROUTER), "--audit"], env=_env, capture_output=True, text=True, check=False)
    check("--audit exits 0 and reports hit/miss counts and raw miss",
          (_audit.returncode, "Total: 2 | Matched: 1 (50.0%) | Missed: 1" in _audit.stdout, "open zoo lip" in _audit.stdout),
          (0, True, True))

print(f"\n{'PASS' if FAILURES == 0 else 'FAILED'} — {FAILURES} failure(s)")
sys.exit(1 if FAILURES else 0)
