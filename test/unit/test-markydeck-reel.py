#!/usr/bin/env python3
"""Unit tests for src/markydeck/markydeck-reel and src/markydeck/markydeck-transcribe."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import wave

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
REEL_BIN = REPO_ROOT / "src" / "markydeck" / "markydeck-reel"
TRANSCRIBE_BIN = REPO_ROOT / "src" / "markydeck" / "markydeck-transcribe"

FAILURES = 0


def check(name: str, got, want) -> None:
    global FAILURES
    if got == want:
        print(f"ok   {name}")
    else:
        FAILURES += 1
        print(f"FAIL {name}: got {got!r}, want {want!r}")


def load_script(name: str, path: pathlib.Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


reel_mod = load_script("markydeck_reel_mod", REEL_BIN)
tr_mod = load_script("markydeck_transcribe_mod", TRANSCRIBE_BIN)

with tempfile.TemporaryDirectory() as td:
    rec_dir = pathlib.Path(td) / "Recordings"

    # 1. Smoke-test CLI rendering off-screen
    proc = subprocess.run(
        [sys.executable, str(REEL_BIN), "--dir", str(rec_dir), "--smoke-test"],
        capture_output=True,
        text=True,
        check=False,
    )
    check("markydeck-reel --smoke-test exits 0", proc.returncode, 0)
    data = json.loads(proc.stdout)
    check("smoke test renders REC badge and Braille reels",
          (data["ok"], data["has_rec_badge"], data["has_braille"], data["reel_rows"] == 8),
          (True, True, True, True))
    check("default dir is created automatically", rec_dir.is_dir(), True)

    # 2. Formatting helpers
    check("fmt_timer formats HH:MM:SS.t", reel_mod.fmt_timer(3661.4), "01:01:01.4")
    check("fmt_bytes formats KB/MB/GB",
          (reel_mod.fmt_bytes(512), reel_mod.fmt_bytes(2048), reel_mod.fmt_bytes(5 * 1024 ** 2), reel_mod.fmt_bytes(10 * 1024 ** 3)),
          ("512 B", "2 KB", "5.0 MB", "10.0 GB"))
    check("fmt_hours_left estimates positive hours for 10 GB free",
          "hrs left" in reel_mod.fmt_hours_left(10 * 1024 ** 3), True)

    # 3. Record -> Pause -> Resume -> Stop/Save WAV lifecycle
    app = reel_mod.ReelApp(recordings_dir=rec_dir, enable_audio=False)
    check("initial state is idle", app.state, "idle")
    app.handle_key(" ")  # start recording
    check("Space starts recording", app.state, "recording")
    assert app.wav_writer is not None and app.current_wav_path is not None
    wav_path = app.current_wav_path
    # Simulate 2 seconds of silent PCM written
    pcm = b"\x00\x00" * (reel_mod.SAMPLE_RATE * 2)
    app.wav_writer.writeframesraw(pcm)
    app.recorded_bytes += len(pcm)

    app.handle_key("\r")  # A / Enter pauses
    check("Enter pauses active recording", app.state, "paused")
    app.handle_key("r")   # resume
    check("r resumes paused recording", app.state, "recording")
    app.handle_key("\x7f")  # X / Backspace stops and saves
    check("Backspace stops & saves recording -> idle", app.state, "idle")
    check("saved WAV exists and has 2.0s duration",
          (wav_path.is_file(), round(reel_mod.wav_duration(wav_path), 1)),
          (True, 2.0))
    check("tape shelf refreshes with saved WAV", len(app.tapes), 1)

    # 4. markydeck-transcribe --dry-run inspects WAV and computes chunks
    long_wav = rec_dir / "long_test.wav"
    with wave.open(str(long_wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        # 100 seconds -> 3 chunks at 45s
        w.writeframes(b"\x00\x00" * (16000 * 100))

    tr_proc = subprocess.run(
        [sys.executable, str(TRANSCRIBE_BIN), "--dry-run", "--chunk-secs", "45", str(long_wav)],
        capture_output=True,
        text=True,
        check=False,
    )
    check("markydeck-transcribe --dry-run exits 0", tr_proc.returncode, 0)
    tr_info = json.loads(tr_proc.stdout)
    check("100s WAV splits into 3 chunks of 45s",
          (tr_info["duration_secs"], tr_info["chunks"], tr_info["out"].endswith(".md")),
          (100.0, 3, True))

    # 5. Markdown rendering output
    md = tr_mod.render_markdown(long_wav, 100.0, [(0.0, "Hello world."), (45.0, "Second chunk.")], 1.2)
    check("rendered markdown carries title, audio name, and timestamped segments",
          ("# Recording — long_test" in md, "`long_test.wav`" in md, "**[00:00]** Hello world." in md, "**[00:45]** Second chunk." in md),
          (True, True, True, True))

    # 6. Esc/q quits cleanly even mid-recording (auto-saves)
    app.handle_key(" ")
    assert app.wav_writer is not None and app.current_wav_path is not None
    auto_wav = app.current_wav_path
    app.wav_writer.writeframesraw(b"\x00\x00" * 16000)
    app.recorded_bytes += 32000
    app.handle_key("\x1b")
    check("Esc sets running=False", app.running, False)
    app.shutdown()
    check("shutdown auto-saves active recording",
          (auto_wav.is_file(), round(reel_mod.wav_duration(auto_wav), 1)),
          (True, 1.0))

    # 7. Multiline status messages are flattened so frame height never overflows
    app.set_status("Line one\nLine two\r\nLine three")
    check("set_status flattens newlines to single line", "\n" not in app.status_msg and "\r" not in app.status_msg, True)
    frame_lines = app.render(90, 26).split("\r\n")
    check("rendered frame never exceeds terminal height", len(frame_lines) <= 26, True)

print(f"\n{'PASS' if FAILURES == 0 else 'FAILED'} — {FAILURES} failure(s)")
sys.exit(1 if FAILURES else 0)
