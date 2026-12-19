# Jarvis — Local Voice Interface Plan

**Goal:** A "Jarvis" — talk to your computer, it talks back, and it *does things* (files, scripts, cameras, whatever pi can reach). Fully local except Tailscale; no cloud LLM, no cloud STT/TTS.

**TL;DR:** The hard parts are already built. llama-swap + the Mac Studio are the brain; pi's tools are the hands. What's left is ears (whisper.cpp on the MacBook Air), a mouth (TTS on the Air), and a glue loop. v0 is one evening of work; a polished v1 is a few days.

---

## 1. What we have (verified 2026-12-19)

### Mac Studio (brain) — headless, reached over Tailscale
- Apple M2 Max, 64 GB RAM
- `llama-server` (llama.cpp) fronted by **llama-swap** (`~/go/bin/llama-swap`, config `~/.config/llama-swap/config.yaml`)
- OpenAI-compatible API at `http://localhost:8080/v1` — llama-swap actually binds `*:8080` (all interfaces), so it's **already reachable from the Air over Tailscale** (verified). Models:
  - `qwen4-35b-a3b` (MoE, reasoning — current default, fast)
  - `qwen3.8-27b`, `inkling-2-mini`, `muse-glimmer-30b`, `blur-detect`
- **pi 1.10.0** (Homebrew), provider `llama-swap`, SDK package `@earendil-works/pi-coding-agent`
- `say` available; portaudio installed

### MacBook Air M5 (ears & mouth) — where the human is
- M5: 10-core CPU, 8/10-core GPU with a **Neural Accelerator per GPU core**, 16-core Neural Engine, 153 GB/s, 16 GB base unified memory, fanless (March 2026 model)
- whisper.cpp benchmark data for base M5: large-v3 ≈ 5–7× realtime, medium ≈ 10×, small ≈ 22×. **large-v3-turbo** (recommended) lands ~25–40× realtime — a 5-second utterance transcribes in well under a second, using ~0.6–1 GB RAM. The Air will not break a sweat.
- Fanless throttling is a non-issue: STT is bursty 1–2 s work, not sustained load.
- **Do not run the LLM on the Air.** 27B/35B models stay on the Studio.

### Integration options for driving pi (from pi docs)
| Interface | Shape | Use when |
|---|---|---|
| **SDK** (`createAgentSession`) | In-process TypeScript (Node/Bun) | Daemon written in TS — preferred for the Jarvis daemon |
| **RPC** (`pi --mode rpc`) | Long-lived subprocess, JSONL on stdin/stdout | Language-independent client, process isolation |
| Print/JSON mode (`pi --print`, `--mode json`) | One-shot | Scripts, quick tests |

Docs live at `/opt/homebrew/Cellar/pi-coding-agent/1.10.0/libexec/lib/node_modules/@earendil-works/pi-coding-agent/docs/` (`sdk.md`, `rpc.md`, `cli-integration.md`, `json.md`).

---

## 2. Architecture

```
M5 MacBook Air (ears & mouth)            Mac Studio (brain)
┌──────────────────────────────┐  TS   ┌─────────────────────────────┐
│ wake word / push-to-talk     │       │ Jarvis daemon (pi SDK)      │
│ mic → VAD → whisper.cpp      │ ────▶ │  createAgentSession()       │
│ (large-v3-turbo, local)      │ text  │  session.prompt()           │
│ TTS playback (say → Piper)   │ ◀──── │  stream text_delta events   │
│ transcripts log              │ deltas│  + pi tools = the hands     │
└──────────────────────────────┘       │  → llama-swap :8080         │
         Tailscale (WireGuard)         │  → qwen4-35b-a3b (warm)     │
                                       └─────────────────────────────┘
```

**Principles:**
- **Audio I/O lives on the Air.** It's the machine you're near; the Studio has no real speakers.
- **Send text, not audio, over Tailscale.** A few KB per turn; WireGuard latency is negligible. (If we ever want centralized STT, whisper.cpp's server mode exposes an OpenAI-compatible `/v1/audio/transcriptions` endpoint — but client-side STT is lower latency and keeps the Studio free for the LLM.)
- **pi is the brain, not just the chatbot.** Its bash/read/edit/write tools are what make this Jarvis instead of a chatbot with a microphone. "Jarvis, clean up my downloads folder" should actually *work*.
- **Persistent session.** Conversation survives restarts via pi session files; compaction handles growth automatically.

---

## 3. Component picks

| Piece | Pick | Why |
|---|---|---|
| STT | **whisper.cpp `large-v3-turbo`** (Q5/Q8 GGUF) | Near large-v3 quality, ~6× faster; 25–40× realtime on M5; `brew install whisper-cpp` |
| STT (alt) | MetalWhisperM5 (Swift + Metal 4) | ~8× faster than whisper-cli on M5 — fun, but stock whisper.cpp is already 100× more than we need |
| TTS v0 | macOS `say` | Zero install, works tonight, robotic |
| TTS v1 | **Piper** (e.g. `en_US-ryan-high`) or **Kokoro-82M** | Genuinely Jarvis-ish; both run comfortably real-time on M5 |
| Wake | v0: push-to-talk hotkey → v1: **openWakeWord** (free/local) or **Porcupine** (most reliable, free access key) | PTT first: reliable, zero false positives, teaches the loop before we add magic |
| VAD | Silero-VAD (or whisper.cpp's built-in VAD) | End-of-utterance detection without a pressed button |
| Brain | llama-swap `qwen4-35b-a3b` via pi SDK | Already running; MoE = fast tokens; pi adds tools |

---

## 4. Phases

### Phase 0 — Prep (~1 h)
- [x] Air: `brew install whisper-cpp portaudio`; download `ggml-large-v3-turbo-q5_0.bin` from `huggingface.co/ggerganov/whisper.cpp`; verify with a test wav. *(Done 2026-12-19: model at `/opt/homebrew/share/whisper-cpp/models/ggml-large-v3-turbo-q5_0.bin`; verified — 3.2 s utterance transcribes in 0.85 s warm.)*
- [x] ~~Make llama-swap reachable from Tailscale~~ — already done: it binds `*:8080` and pi sessions on the Air connect over Tailscale today. (It's also exposed to anything on the LAN — Tailscale ACLs / firewall are the guard, if that ever matters.)
- [x] Capture the Studio's Tailscale MagicDNS name into the client config (MagicDNS is active on the tailnet). *(Done: `patricks-mac-studio.tail5e108.ts.net` → `~/jarvis/client/config.json`; LLM round trip verified at ~0.9 s warm.)*
- [ ] Keep the model warm so the first request doesn't pay a load penalty: raise llama-swap's idle timeout or ping `/v1/models` every few minutes (cron/launchd on the Studio).

### Phase 1 — v0: push-to-talk loop (~one evening, ~250 lines)
Client on the Air, Python or Bun/TS. No daemon yet — call llama-swap's OpenAI endpoint directly.

Loop: hold hotkey → record 16 kHz mono → release → whisper-cli → POST chat completion (`qwen4-35b-a3b`, system prompt: "You are Jarvis. Reply in ≤2 sentences unless asked for detail; your reply is spoken aloud, so no markdown/emojis.") → `say` the reply → log transcript.

**Acceptance:** hold hotkey, ask a question, hear an answer out loud, transcript lands in a log file. Latency to first spoken word ≤ ~5 s.

Sketch (Python):
```python
# record → transcribe → ask → speak
subprocess.run(["whisper-cli", "-m", TURBO, "-f", "utterance.wav",
                "-otxt", "-np"], check=True)
text = open("utterance.txt").read().strip()
resp = requests.post(f"{STUDIO}/v1/chat/completions", json={
    "model": "qwen4-35b-a3b",
    "messages": [{"role": "system", "content": SYSTEM},
                 {"role": "user", "content": text}],
    "stream": True,
})
speak(collect_stream_text(resp))   # say -v ... or Piper
```

### Phase 2 — v1: the Jarvis daemon + real tools (1–2 days)
Replace the direct llama-swap call with a **daemon on the Studio** wrapping pi, so Jarvis gets tools and a persistent session:

- Bun/TS daemon using the pi SDK, exposed over WebSocket (or Unix socket + SSH/Tailscale port-forward):

```ts
import { createAgentSession } from "@earendil-works/pi-coding-agent";

const { session } = await createAgentSession();          // persistent session
session.subscribe((e) => {
  if (e.type === "message_update" &&
      e.assistantMessageEvent.type === "text_delta")
    ws.send({ type: "delta", text: e.assistantMessageEvent.delta });
});

ws.on("message", async (msg) => {
  if (msg.type === "abort") return session.abort();       // barge-in hook
  await session.prompt(msg.text);
});
```

- Run it as a launchd service on the Studio; auto-start with llama-swap.
- Air client switches from "POST to llama-swap" to "WebSocket to daemon."
- **Streaming TTS:** speak sentence-by-sentence as deltas arrive instead of waiting for the full reply.
- Upgrade voice: Piper (or Kokoro) with a chosen voice; keep `say` as fallback.
- System prompt/persona file for the session (Jarvis personality, "spoken output" rules, known environment facts).

**Acceptance:** "Jarvis, create a file on the Desktop called test.txt with today's date" → the file exists. Conversation continues across daemon restarts. First audio starts while the LLM is still generating.

*(If we ever want the client in a language other than TS, pi's RPC mode — `pi --mode rpc`, JSONL on stdin/stdout — is the documented alternative; see `docs/rpc.md`.)*

### Phase 3 — v2: always-on Jarvis (2–4 days)
- **Wake word:** openWakeWord or Porcupine listening locally on the Air; on detection, play a cue and start recording. (Push-to-talk stays as fallback.)
- **VAD** for hands-free end-of-utterance detection.
- **Barge-in:** mic keeps running during TTS playback; speaking over Jarvis calls `session.abort()` + stops playback. *This is the fiddliest part — budget real time.*
- Echo management: headphones, or acoustic echo cancellation (or accept "hold to interrupt" semantics).
- Error polish: missed wake words, mic muted, daemon down → spoken/text fallbacks.

**Acceptance:** say "Jarvis" from across the room, have a 3-turn conversation hands-free, interrupt mid-sentence successfully.

### Phase 4 — Stretch (ongoing)
- Smart-home / camera hooks via pi's bash tool (we already have cameras.md, ring scan scripts, etc. in this workspace).
- Proactive notifications: Studio-side events → daemon → spoken alert on the Air.
- Vision: the local models take image input — "Jarvis, what is this?" with a photo from the Air.
- Multi-device: same daemon behind Tailscale, voice clients on phone/iPad.
- MetalWhisperM5 if we ever want STT to vanish entirely.

---

## 5. Latency budget (target: conversational)

| Stage | Estimate |
|---|---|
| Wake word / hotkey | instant |
| End-of-utterance (VAD tail) | 0.3–0.7 s |
| STT (5 s utterance, turbo on M5) | 0.2–0.5 s |
| Tailscale round trip | ~0.01 s |
| LLM time-to-first-token (qwen4-35b-a3b, warm) | 0.5–1.5 s |
| First TTS audio (sentence streaming, Piper) | +0.3–1 s |
| **Total to first spoken word** | **~2–4 s** ✅ |

Cold-start risk: if the model got unloaded, first request pays a model load (tens of seconds). Phase 0's keep-warm ping removes this.

---

## 6. Risks & mitigations

| Risk | Mitigation |
|---|---|
| llama-swap unloads idle model → slow first reply | Keep-warm ping / raise idle timeout (Phase 0) |
| TTS echo into mic (false wake, barge-in loops) | Headphones first; AEC later; "hold to interrupt" semantics |
| Wake-word false positives | Confidence threshold + re-confirmation for destructive actions ("Say 'yes' to delete") |
| Destructive tools via voice | pi's permission model + a voice-specific system prompt requiring confirmation for destructive commands |
| Fanless Air throttling | Non-issue for bursty STT; worst case, drop to medium model |
| Barge-in complexity | Deferred to Phase 3; v0/v1 ship without it |
| Daemon/network down | Client falls back to direct llama-swap chat (v0 behavior) |

Privacy note: everything stays on devices you own; the only network path is WireGuard between your two machines.

---

## 7. Proposed repo layout

```
~/jarvis/
├── client/            # runs on the Air
│   ├── jarvis.py      # or .ts — main loop (Phase 1)
│   ├── stt.ts/py      # whisper.cpp wrapper
│   ├── tts.ts/py      # say / Piper wrapper
│   └── wake.ts/py     # (Phase 3) wake word + VAD
├── studio/
│   └── daemon/        # runs on the Mac Studio (Phase 2)
│       ├── index.ts   # pi SDK ↔ WebSocket bridge
│       └── persona.md # Jarvis system prompt
└── jarvis.md          # this plan
```

---

## 8. Immediate next steps

1. Phase 0 checklist (whisper-cpp on the Air, keep-warm ping — Tailscale reachability is already solved).
2. Build the Phase 1 client — one evening to a talking v0.
3. Feel it for a week, then decide whether v1 (daemon + tools + Piper voice) is worth the weekend.

**Bottom line:** v0 tonight, useful Jarvis this weekend, Iron-Man-ish in a couple of weeks of evenings. The only genuinely hard feature (barge-in) is deliberately last.