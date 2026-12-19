# Jarvis — local voice interface

**Talk to your computer. It talks back. And it *does things*.**

Jarvis is a fully local voice assistant: speech-to-text on your laptop, text-to-speech
back, and a local LLM brain on a home Mac Studio — no cloud anywhere in the loop.
The long-term goal (see [PLAN.md](PLAN.md)) is for the brain to be a full agent —
pi's tools as "hands" — so *"Jarvis, clean up my downloads folder"* actually works,
not just chats.

```
M5 MacBook Air (ears & mouth)            Mac Studio (brain)
┌──────────────────────────────┐         ┌─────────────────────────────┐
│ push-to-talk (space)         │         │ llama-swap :8080            │
│ mic → ffmpeg → WAV           │  text   │ qwen4-35b-a3b (warm)        │
│ whisper.cpp large-v3-turbo   │ ──────▶ │ (OpenAI-compatible API)     │
│ `say` TTS playback           │ ◀────── │                             │
│ transcript log               │ deltas  │ later: Jarvis daemon (pi)   │
└──────────────────────────────┘         └─────────────────────────────┘
              Tailscale (WireGuard, MagicDNS)
```

**Design principles**

- **Audio I/O lives on the laptop** — it's the machine you're near; the Studio is headless.
- **Text, not audio, crosses Tailscale** — a few KB per turn; latency is negligible.
- **Everything is local** — STT via whisper.cpp, LLM via llama-swap on the Studio,
  TTS via macOS `say` (Piper planned for v1). No cloud LLM, no cloud STT/TTS.

## Repository layout

```
client/
  jarvis.py      v0 push-to-talk client (runs on the MacBook Air)
  config.json    Studio endpoint, whisper model, TTS, mic preferences
studio/
  daemon/        (planned) pi-SDK daemon that gives Jarvis "hands"
logs/
  jarvis.log     per-turn transcript log (gitignored)
PLAN.md          full architecture & phase plan
```

## The v0 loop

1. Press **space** → recording starts (ping cue plays); press **space** again to stop
   (20 s safety cap). Mic is re-resolved by name on every recording, so AirPods can
   connect/disconnect mid-session.
2. A volume gate rejects recordings that are too quiet (*"I didn't catch that."*).
3. **whisper.cpp `large-v3-turbo`** transcribes locally (~0.85 s for a 3 s utterance on M5).
4. The transcript (+ last 12 turns of history) goes to the Studio's
   `qwen4-35b-a3b` over Tailscale (~1 s round trip warm).
5. The reply is stripped of markdown and spoken aloud via `say`.
6. The turn (transcript, reply, per-stage timings) is appended to `logs/jarvis.log`.

Verified latency budget: warm STT 3.2 s audio → 0.85 s; LLM round trip ~0.9–1.6 s.
Time to first spoken word is comfortably under the 5 s target.

## Requirements (client machine)

- macOS (uses `avfoundation`, `afplay`, `say`)
- `brew install ffmpeg whisper-cpp`
- whisper.cpp model: `ggml-large-v3-turbo-q5_0.bin`
  (installed at `/opt/homebrew/share/whisper-cpp/models/` by default)
- Network reachability to the Studio over Tailscale (MagicDNS configured)

## Usage

```sh
python3 client/jarvis.py               # interactive push-to-talk loop
python3 client/jarvis.py --list-mics   # show available input devices
python3 client/jarvis.py --mic AirPods # pin a mic by name substring or index
python3 client/jarvis.py --selftest    # run one turn on a WAV (no mic needed)
```

Keys: **space** = start/stop recording, **q** / Ctrl-C = quit.

## Configuration

Everything lives in `client/config.json`:

| Key | Purpose |
|---|---|
| `studio.base_url` / `model` | llama-swap endpoint on the Studio + model name |
| `stt.*` | whisper-cli path, model path, sample rate |
| `tts.engine` / `voice` | currently `say`; Piper planned for v1 |
| `mic_prefer` | mic name substrings in priority order (falls back to any device) |
| `system_prompt` | persona: short spoken replies, no markdown/emojis |
| `log_dir` | where per-turn logs are written |

## Roadmap (details in [PLAN.md](PLAN.md))

- **v0 (done):** push-to-talk loop above.
- **v1:** Piper TTS for a better voice, wake word (openWakeWord/Porcupine),
  VAD for hands-free end-of-utterance detection.
- **v2:** a Jarvis daemon on the Studio driven by the **pi SDK**, so replies can
  trigger real tool use — files, scripts, cameras — instead of just conversation.

## License

GPL-3.0 — see [LICENSE](LICENSE).