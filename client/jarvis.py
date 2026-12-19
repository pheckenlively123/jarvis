#!/usr/bin/env python3
"""Jarvis v0 — push-to-talk voice client for the M5 MacBook Air.

Loop: [space] start recording -> [space] stop -> whisper.cpp STT (local)
      -> chat completion on the Mac Studio over Tailscale -> `say` the reply
      -> log the turn to <repo>/logs/jarvis.log

Keys:  space = start/stop recording   q or Ctrl-C = quit
Usage: python3 jarvis.py [--selftest [wav]] [--list-mics] [--mic NAME_OR_INDEX]

Mic selection: config `mic_prefer` name substrings in priority order, falling
back to ANY available input device. Re-resolved on every recording, so mics
can connect/disconnect mid-session.
"""

import json
import re
import select
import signal
import subprocess
import sys
import termios
import tty
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
START_CUE = "/System/Library/Sounds/Ping.aiff"
MAX_RECORD_SECS = 20          # safety cap; space stops early
QUIET_DB = -45.0              # below this max volume: "didn't catch that"
HISTORY_TURNS = 12            # messages (user+assistant) kept for context


# ---------------------------------------------------------------- config

def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


# ---------------------------------------------------------------- mic

def list_audio_devices():
    """Return [(index, name)] of avfoundation audio devices, parsed from ffmpeg."""
    p = subprocess.run(
        ["ffmpeg", "-hide_banner", "-f", "avfoundation",
         "-list_devices", "true", "-i", ""],
        capture_output=True, text=True)
    devices, in_audio = [], False
    for line in p.stderr.splitlines():
        if "AVFoundation audio devices" in line:
            in_audio = True
            continue
        if in_audio:
            m = re.match(r"\[AVFoundation indev @ \w+\]\s+\[(\d+)\]\s+(.+?)\s+\[uid:", line)
            if m:
                devices.append((int(m.group(1)), m.group(2).strip()))
    return devices


def resolve_mic(cfg, override=None):
    """Pick a mic: explicit override > config preference > any available device.

    Indices shift between runs, so we always resolve by name.
    """
    devices = list_audio_devices()
    if not devices:
        raise RuntimeError("no audio input devices found")
    if override is not None:
        for idx, name in devices:
            if str(idx) == override or override.lower() in name.lower():
                return idx, name
        raise RuntimeError(
            f"no mic matching {override!r}; available: "
            + ", ".join(f"[{i}] {n}" for i, n in devices))
    for want in cfg.get("mic_prefer", []):
        for idx, name in devices:
            if want.lower() in name.lower():
                return idx, name
    return devices[0]  # any mic will do


# ---------------------------------------------------------------- audio

def start_recording(wav_path, mic_idx):
    proc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error",
         "-f", "avfoundation", "-i", f":{mic_idx}",
         "-t", str(MAX_RECORD_SECS),
         "-ar", "16000", "-ac", "1", str(wav_path)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.Popen(["afplay", START_CUE],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc


def stop_recording(proc):
    proc.send_signal(signal.SIGINT)   # ffmpeg finalizes the WAV header on SIGINT
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def measure_max_volume(wav_path):
    p = subprocess.run(
        ["ffmpeg", "-i", str(wav_path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True)
    m = re.search(r"max_volume:\s*(-?[\d.]+) dB", p.stderr)
    return float(m.group(1)) if m else -100.0


# ---------------------------------------------------------------- stt

def transcribe(wav_path, cfg):
    stt = cfg["stt"]
    out_base = Path("/tmp") / f"jarvis-turn-{datetime.now():%H%M%S.%f}"
    p = subprocess.run(
        [stt["whisper_cli"], "-m", stt["model_path"],
         "-f", str(wav_path), "-otxt", "-np", "-of", str(out_base)],
        capture_output=True, text=True)
    txt_file = Path(str(out_base) + ".txt")
    text = txt_file.read_text().strip() if txt_file.exists() else ""
    for f in (txt_file, Path(str(out_base) + ".srt")):
        f.unlink(missing_ok=True)
    if p.returncode != 0 and not text:
        raise RuntimeError(f"whisper failed: {p.stderr[-300:]}")
    return text


# ---------------------------------------------------------------- brain

def ask_llm(messages, cfg):
    url = cfg["studio"]["base_url"].rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg["studio"]["model"],
        "messages": [{"role": "system", "content": cfg["system_prompt"]}] + messages,
        "stream": False,
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as r:
        data = json.load(r)
    return data["choices"][0]["message"]["content"].strip()


def clean_for_speech(text):
    text = re.sub(r"```.*?```", lambda m: m.group(0).strip("`"), text, flags=re.S)
    text = re.sub(r"^[#*\-_]+\s*", "", text, flags=re.M)
    return " ".join(text.split())


# ---------------------------------------------------------------- mouth

def speak(text, cfg):
    tts = cfg["tts"]
    cmd = ["say"]
    if tts.get("voice"):
        cmd += ["-v", tts["voice"]]
    subprocess.run(cmd + [clean_for_speech(text)], check=False)


# ---------------------------------------------------------------- logging

def log_turn(cfg, entry):
    log_dir = Path(cfg["log_dir"])
    log_dir.mkdir(parents=True, exist_ok=True)
    entry["ts"] = datetime.now().isoformat(timespec="seconds")
    with open(log_dir / "jarvis.log", "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- keys

class Keys:
    """Raw-mode single-keypress reader for the terminal."""

    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.old = termios.tcgetattr(self.fd)

    def __enter__(self):
        tty.setraw(self.fd)
        return self

    def __exit__(self, *exc):
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)

    def poll(self, timeout=None):
        """Return the pressed key (' ', 'q', ...) or None."""
        r, _, _ = select.select([sys.stdin], [], [], timeout)
        if not r:
            return None
        ch = sys.stdin.read(1)
        return {"\x03": "q", "\x04": "q"}.get(ch, ch)


# ---------------------------------------------------------------- pipeline

def run_turn(wav_path, cfg, history, mic_name):
    """volume gate -> STT -> LLM -> TTS -> log. Returns assistant reply or None."""
    t0 = datetime.now()

    if not wav_path.exists() or wav_path.stat().st_size < 2000:
        print("    recording failed — mic unavailable? try again")
        speak("I couldn't record that.", cfg)
        log_turn(cfg, {"transcript": None, "reply": None,
                       "reason": "recording failed", "mic": mic_name})
        return None

    vol = measure_max_volume(wav_path)
    print(f"    level: {vol:.1f} dB")
    if vol < QUIET_DB:
        say = "I didn't catch that."
        print(f"jarvis > {say}")
        speak(say, cfg)
        log_turn(cfg, {"transcript": None, "reply": say, "reason": "too quiet",
                       "max_volume_db": vol, "mic": mic_name})
        return None

    t1 = datetime.now()
    transcript = transcribe(wav_path, cfg)
    print(f"    you   > {transcript!r}  ({(datetime.now() - t1).total_seconds():.1f}s)")
    if not transcript:
        say = "I didn't catch that."
        speak(say, cfg)
        log_turn(cfg, {"transcript": "", "reply": say, "reason": "empty transcript",
                       "mic": mic_name})
        return None
    history.append({"role": "user", "content": transcript})

    t2 = datetime.now()
    try:
        reply = ask_llm(history[-HISTORY_TURNS:], cfg)
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        reply = "Sorry, I can't reach my brain right now."
        print(f"    llm error: {e}")
    t3 = datetime.now()
    print(f"    jarvis> {reply}  ({(t3 - t2).total_seconds():.1f}s)")
    speak(reply, cfg)
    if reply.startswith("Sorry,"):
        history.pop()  # don't feed failures back as conversation
    else:
        history.append({"role": "assistant", "content": reply})
    log_turn(cfg, {
        "transcript": transcript, "reply": reply, "mic": mic_name,
        "stt_secs": round((t2 - t1).total_seconds(), 2),
        "llm_secs": round((t3 - t2).total_seconds(), 2),
        "total_secs": round((datetime.now() - t0).total_seconds(), 2),
    })
    return reply


def selftest(cfg, wav):
    wav = Path(wav)
    if not wav.exists():
        sys.exit(f"selftest: no such wav: {wav}")
    print(f"selftest on {wav}")
    run_turn(wav, cfg, [], mic_name="(selftest)")


def parse_args():
    opts = {"selftest": False, "list_mics": False, "mic": None}
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--selftest":
            opts["selftest"] = True
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                opts["selftest"] = argv[i + 1]
                i += 1
        elif a == "--list-mics":
            opts["list_mics"] = True
        elif a == "--mic" and i + 1 < len(argv):
            opts["mic"] = argv[i + 1]
            i += 1
        i += 1
    return opts


def main():
    cfg = load_config()
    opts = parse_args()

    if opts["list_mics"]:
        for idx, name in list_audio_devices():
            print(f"[{idx}] {name}")
        return

    if opts["selftest"]:
        wav = (opts["selftest"] if isinstance(opts["selftest"], str)
               else "/tmp/airpods-test2.wav")
        selftest(cfg, wav)
        return

    try:
        mic_idx, mic_name = resolve_mic(cfg, opts["mic"])
    except RuntimeError as e:
        sys.exit(f"jarvis: {e}")

    print(f"jarvis v0 — mic: [{mic_idx}] {mic_name} — brain: {cfg['studio']['magic_dns']}")
    print("[space] start/stop recording    [q] quit")
    wav = Path("/tmp/jarvis-utterance.wav")
    history = []

    with Keys() as keys:
        while True:
            key = keys.poll()
            if key is None:
                continue
            if key == "q":
                print("\nbye.")
                return
            if key != " ":
                continue

            # Re-resolve per recording: mics come and go mid-session, and
            # device indices shift.
            try:
                mic_idx, mic_name = resolve_mic(cfg, opts["mic"])
            except RuntimeError as e:
                print(f"\n  {e}")
                continue
            print(f"\n● recording from [{mic_idx}] {mic_name}… (space to stop)")
            proc = start_recording(wav, mic_idx)
            while proc.poll() is None:
                if keys.poll(0.1) == " ":
                    stop_recording(proc)
                    break
            else:
                print("  (hit the 20s cap)")
            print("● stopped, thinking…")

            try:
                run_turn(wav, cfg, history, mic_name)
            except RuntimeError as e:
                print(f"  error: {e}")
            wav.unlink(missing_ok=True)


if __name__ == "__main__":
    main()