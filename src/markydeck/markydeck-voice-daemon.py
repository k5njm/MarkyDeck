#!/usr/bin/env python3
"""MarkyDeck Offline Voice Input Daemon (Parakeet TDT 0.6B v3 int8 via sherpa-onnx).

Listens on $XDG_RUNTIME_DIR/markydeck-voice.sock for:
  ptt-down  — start Push-to-Talk dictation; quick triple-tap (<0.65s) toggles latch
  ptt-up    — stop PTT dictation, transcribe offline, type via wtype
  cmd-down  — open cheat sheet + start OS Voice Command recording (R5)
  cmd-up    — quick tap (<0.30s) pins/toggles cheat sheet; hold executes command
  toggle    — toggle latched dictation
  status    — returns idle | recording | latched | command

Also writes idle | recording | transcribing to $XDG_RUNTIME_DIR/voxtype/state
so Omarchy's native top-bar dictation indicator lights up automatically.
"""
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import wave

import numpy as np
import sherpa_onnx

UID = os.getuid()
RUNTIME_DIR = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{UID}"))
SOCK_PATH = str(RUNTIME_DIR / "markydeck-voice.sock")
WAV_PATH = str(RUNTIME_DIR / "markydeck-voice.wav")
VOXTYPE_STATE = RUNTIME_DIR / "voxtype" / "state"
MODEL_DIR = pathlib.Path(
    os.environ.get(
        "MARKYDECK_VOICE_MODEL_DIR",
        str(pathlib.Path.home() / ".local/share/markydeck-voice/models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"),
    )
)


def wayland_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", str(RUNTIME_DIR))
    if "WAYLAND_DISPLAY" not in env:
        for p in sorted(RUNTIME_DIR.glob("wayland-*")):
            if not p.name.endswith(".lock"):
                env["WAYLAND_DISPLAY"] = p.name
                break
    return env


def set_voxtype_state(state: str) -> None:
    try:
        VOXTYPE_STATE.parent.mkdir(parents=True, exist_ok=True)
        VOXTYPE_STATE.write_text(state)
    except Exception:
        pass


_notify_lock = threading.Lock()
_notify_id = 0


def _send_notify(title: str, body: str, urgency: str, timeout_ms: int, replace: bool) -> None:
    global _notify_id
    with _notify_lock:
        try:
            omarchy_notify = shutil.which("omarchy-notification-send")
            if omarchy_notify:
                cmd = [
                    omarchy_notify,
                    "-g", "󰍬",
                    "-u", urgency,
                    "-t", str(timeout_ms),
                    "--transient",
                    "-p",
                ]
                if replace and _notify_id > 0:
                    cmd.extend(["-r", str(_notify_id)])
                cmd.extend([title, body])
            else:
                cmd = [
                    "notify-send",
                    "-a", "MarkyDeck Voice",
                    "-u", urgency,
                    "-t", str(timeout_ms),
                    "-h", "boolean:transient:true",
                    "-p",
                ]
                if replace and _notify_id > 0:
                    cmd.extend(["-r", str(_notify_id)])
                cmd.extend([title, body])
            res = subprocess.run(
                cmd,
                env=wayland_env(),
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            out = (res.stdout or "").strip().splitlines()
            if out and out[-1].strip().isdigit():
                _notify_id = int(out[-1].strip())
        except Exception:
            pass


def notify(
    title: str,
    body: str = "",
    urgency: str = "low",
    timeout_ms: int = 5000,
    replace: bool = True,
) -> None:
    threading.Thread(
        target=_send_notify,
        args=(title, body, urgency, timeout_ms, replace),
        daemon=True,
    ).start()


def main() -> int:
    print("markydeck-voice: loading Parakeet TDT v3 int8...", flush=True)
    t0 = time.monotonic()
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(MODEL_DIR / "encoder.int8.onnx"),
        decoder=str(MODEL_DIR / "decoder.int8.onnx"),
        joiner=str(MODEL_DIR / "joiner.int8.onnx"),
        tokens=str(MODEL_DIR / "tokens.txt"),
        num_threads=int(os.environ.get("MARKYDECK_VOICE_THREADS", "4")),
        model_type="nemo_transducer",
    )
    print(f"markydeck-voice: model ready in {time.monotonic() - t0:.2f}s", flush=True)
    set_voxtype_state("idle")

    rec_proc: subprocess.Popen | None = None
    rec_started = 0.0
    rec_mode = "ptt"
    cmd_cheatsheet_was_open = False
    latched = False
    tap_times: list[float] = []

    def resolve_helper(name: str) -> str | None:
        for d in (os.path.expanduser("~/.local/bin"), "/usr/local/bin"):
            cand = os.path.join(d, name)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        return shutil.which(name)

    def cheatsheet_ctl(verb: str) -> bool:
        sheet = resolve_helper("markydeck-cheatsheet")
        if not sheet:
            return False
        res = subprocess.run(
            [sheet, verb],
            env=wayland_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
        return res.returncode == 0

    def show_osd(icon: str, msg: str, duration_ms: int = 1500) -> None:
        osd = shutil.which("omarchy-osd")
        if not osd:
            return
        try:
            subprocess.Popen(
                [osd, "-i", icon, "-m", msg, "-d", str(duration_ms)],
                env=wayland_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass

    def start_recording(mode: str = "ptt") -> None:
        nonlocal rec_proc, rec_started, rec_mode
        if rec_proc is not None and rec_proc.poll() is None:
            return
        try:
            os.unlink(WAV_PATH)
        except FileNotFoundError:
            pass
        rec_proc = subprocess.Popen(
            ["pw-record", "--rate=16000", "--channels=1", "--format=s16", WAV_PATH],
            env=wayland_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        rec_started = time.monotonic()
        rec_mode = mode
        set_voxtype_state("recording")
        if mode == "command":
            show_osd("󰍬", "Listening for command...", duration_ms=6000)
        else:
            label = "Listening (LATCHED — press ☰ to stop)" if mode == "latch" else "Listening (release ☰ to type)"
            notify("Voice Input", label, timeout_ms=15000 if mode == "latch" else 10000, replace=False)

    def stop_and_transcribe() -> None:
        nonlocal rec_proc
        if rec_proc is None:
            return
        proc = rec_proc
        mode = rec_mode
        rec_proc = None
        dur = time.monotonic() - rec_started
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=2)
        except Exception:
            proc.kill()

        if mode == "command":
            # Quick tap (<0.30s): toggle/pin cheat sheet without running a voice command.
            if dur < 0.30:
                set_voxtype_state("idle")
                if cmd_cheatsheet_was_open:
                    cheatsheet_ctl("close")
                return
            # Command hold: close the overlay BEFORE transcription so Hyprland
            # restores focus to the underlying app before the command executes.
            cheatsheet_ctl("close")
            if not os.path.exists(WAV_PATH) or os.path.getsize(WAV_PATH) < 1000:
                set_voxtype_state("idle")
                show_osd("󰋗", "No speech detected", duration_ms=1200)
                return
            set_voxtype_state("transcribing")
            try:
                with wave.open(WAV_PATH, "rb") as w:
                    sr = w.getframerate()
                    raw = w.readframes(w.getnframes())
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                stream = recognizer.create_stream()
                stream.accept_waveform(sr, samples)
                recognizer.decode_stream(stream)
                text = stream.result.text.strip()
                if text:
                    router = resolve_helper("markydeck-voice-router")
                    if router:
                        subprocess.run([router, text], env=wayland_env(), check=False)
                    else:
                        notify("Voice Command", "markydeck-voice-router not installed", urgency="normal", timeout_ms=2500)
                else:
                    show_osd("󰋗", "No speech detected", duration_ms=1200)
            except Exception as exc:
                print(f"markydeck-voice: command error: {exc}", file=sys.stderr, flush=True)
                notify("Voice Command Error", str(exc)[:80], urgency="normal", timeout_ms=3000)
            finally:
                set_voxtype_state("idle")
            return

        if dur < 0.25 or not os.path.exists(WAV_PATH) or os.path.getsize(WAV_PATH) < 1000:
            set_voxtype_state("idle")
            notify("Voice Input", "Cancelled (too short)", timeout_ms=1000)
            return
        set_voxtype_state("transcribing")
        try:
            with wave.open(WAV_PATH, "rb") as w:
                sr = w.getframerate()
                raw = w.readframes(w.getnframes())
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            t1 = time.monotonic()
            stream = recognizer.create_stream()
            stream.accept_waveform(sr, samples)
            recognizer.decode_stream(stream)
            text = stream.result.text.strip()
            ms = int((time.monotonic() - t1) * 1000)
            if text:
                subprocess.run(["wtype", "-d", "1", "--", text], env=wayland_env(), check=False)
                preview = text if len(text) <= 60 else text[:57] + "..."
                notify(f"Typed ({ms}ms)", preview, timeout_ms=2000)
            else:
                notify("Voice Input", "No speech detected", timeout_ms=1200)
        except Exception as exc:
            print(f"markydeck-voice: error: {exc}", file=sys.stderr, flush=True)
            notify("Voice Error", str(exc)[:80], urgency="normal", timeout_ms=3000)
        finally:
            set_voxtype_state("idle")

    if os.path.exists(SOCK_PATH):
        os.unlink(SOCK_PATH)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK_PATH)
    srv.listen(8)
    print(f"markydeck-voice: listening on {SOCK_PATH}", flush=True)

    while True:
        conn, _ = srv.accept()
        with conn:
            cmd = conn.recv(128).decode(errors="ignore").strip()
            now = time.monotonic()
            if cmd == "ptt-down":
                tap_times[:] = [t for t in tap_times if now - t < 0.65]
                tap_times.append(now)
                if len(tap_times) >= 3:
                    tap_times.clear()
                    latched = not latched
                    if latched:
                        start_recording("latch")
                    else:
                        stop_and_transcribe()
                elif latched:
                    latched = False
                    stop_and_transcribe()
                else:
                    start_recording("ptt")
            elif cmd == "ptt-up":
                if not latched and rec_mode != "command":
                    stop_and_transcribe()
            elif cmd == "cmd-down":
                cmd_cheatsheet_was_open = cheatsheet_ctl("is-open")
                if not cmd_cheatsheet_was_open:
                    cheatsheet_ctl("open")
                start_recording("command")
            elif cmd == "cmd-up":
                if rec_mode == "command":
                    stop_and_transcribe()
            elif cmd == "toggle":
                if rec_proc is not None and rec_proc.poll() is None:
                    latched = False
                    stop_and_transcribe()
                else:
                    latched = True
                    start_recording("latch")
            elif cmd == "status":
                state = "latched" if latched else (rec_mode if rec_proc else "idle")
                conn.sendall(state.encode())


if __name__ == "__main__":
    raise SystemExit(main())
