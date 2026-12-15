# Cyberdaemon Lite

[![CI](https://github.com/Wolframium1911/Cyberdaemon-Lite/actions/workflows/ci.yml/badge.svg)](https://github.com/Wolframium1911/Cyberdaemon-Lite/actions/workflows/ci.yml) ![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-red) ![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-red)

**A desktop AI companion you can talk to, who remembers what you tell her and shows you where she learned it.**

She lives in a browser tab on your own computer. Give her a name, a face (any VRM avatar) and a personality, and pick a brain: a local model or a free cloud one. Then just talk, hands-free. She answers in her own voice, her lips move with it, and her eyes follow your cursor. Share your screen and she looks at it when you speak.

Cyberdaemon Lite (CD Lite for short) is the free, public slice of CyberDaemon, a private research runtime. It runs entirely on `127.0.0.1`, you never edit a config file, and every part can run for free.

![CD Lite: the stage, the call bar and the chat panel](docs/img/cd-lite-home.png)

| | CD Lite (this repo, free) | CyberDaemon (private) |
|---|---|---|
| Brain | Ollama, LM Studio, llama.cpp, OpenRouter (free models), OpenAI | Same, plus a custom local inference server |
| Voice | Hands-free talk, push-to-talk, local or cloud voices | Voice in the desktop app and the phone bridge |
| Face | Any VRM avatar or the built-in face, lip sync, gaze | Desktop app with a custom VRM avatar |
| Memory | Local SQLite, every fact with its source, teach and forget in the app | Shared across the desktop app and its agents |
| Guardrails | Reply, kernel and egress guards, with tests | The same guards plus a code-harness review loop |
| Install | One script, then a three-step setup in the browser | Not distributed |
| Support | As is, issues are not triaged | Not distributed |

## What you get

- **Hands-free talk.** Tap **MIC** and just talk. She hears you and answers out loud, and her mouth moves with the audio you actually hear. If you prefer push-to-talk, hold **Space**.
- **Memory you can see.** Say "remember that I take my coffee black" and she keeps it right away, so the reply she is writing already knows it. Every memory shows where it came from ("you said", "you pinned it in chat", "you taught her") and when. Replies that used a memory say so. Open the memory panel to teach her something or make her forget it.
- **Any personality.** Start from a preset (CD, Study buddy, Coach, Game master) or write your own. Her name is set in one place and the prompt follows it.
- **Any face.** Drop a `.vrm` file on the stage. Her eyes and head follow your cursor, she blinks, and she frames herself above the call bar. With no avatar, the built-in face works out of the box.
- **Screen sharing.** Turn on **VISION** and pick a window or screen. Each message you send then carries one snapshot of it to her brain. Nothing is recorded or stored. This needs a brain that can see images.
- **Free all the way.** A free OpenRouter model for her brain, Groq's free tier (or local Whisper) for hearing you, and a local or free voice for speaking. No credit card.
- **No config files.** Setup asks three things: her name, her face and her brain. Everything else is in Settings, and each setting explains itself.

## Quickstart

You need Python 3.10 or newer.

```sh
git clone https://github.com/Wolframium1911/Cyberdaemon-Lite.git
cd Cyberdaemon-Lite
```

**Windows**

```powershell
install.bat
start.bat
```

**Linux or macOS**

```sh
./install.sh
./start.sh
```

`install` creates a `.venv` in this folder and installs CD Lite into it (with `uv` when it is on PATH, otherwise `pip`). It then copies `config.example.yaml` to `config.yaml` if you do not have one yet, and runs `cd-lite doctor`. Add `--voice` (`install.bat --voice`, `./install.sh --voice`) to also install local Whisper for speech-to-text.

`start` runs `cd-lite serve --open`. That starts the local server on `http://127.0.0.1:8765` and opens it in your browser. Your first visit walks you through setup.

## The free path

1. **Brain:** create a free key at [openrouter.ai/keys](https://openrouter.ai/keys) and paste it in setup. Setup lists OpenRouter's free models and picks one for you. If you already run Ollama, LM Studio or llama.cpp, setup finds it and picks it instead, and no key is needed. A server on another port or another computer works too: set its **Server address** on its card.
2. **Hearing you:** in **Settings > Voice > Your voice (ASR)**, pick **Groq Whisper (cloud, free tier)** and paste a free key from https://console.groq.com/keys . Groq's free plan allows 100 transcription requests a day (10 a minute) with the whisper-large-v3-turbo model. Or install the voice extra and use **Whisper (local)**, which never leaves your computer (see [Local Whisper](#local-whisper)).
3. **Her voice:** in **Settings > Voice > Her voice (TTS)**, pick **Fish Audio** (free models with a free key) or a **Local voice server**: Kokoro, or any OpenAI-compatible speech server on your computer. Set its address, and its voices fill the Voice list. Or leave her text-only.

![Settings: separate slots for her voice and yours](docs/img/cd-lite-settings-voice.png)

## Talking to her

| Control | What it does |
|---|---|
| **MIC** | Starts or stops hands-free listening. A grey "OFF" means nothing can listen yet: tap it and Settings opens where you can fix that. |
| **Hold Space** | Push-to-talk, while you are not typing. |
| **M** | Toggles the mic. |
| **VOICE** | Turns her voice on or off. |
| **VISION** | Shares a screen or window. A small chip in the corner shows it is on; hover over it to see the preview. |
| **END** | Hangs up: stops listening, stops her reply and stops sharing. |
| **Esc** | Stops her current reply. Sending a new message while she talks also cuts her off. |

Every message has quick actions: **Copy**, **Say it again** on her replies and **Remember this** on yours.

## Memory with provenance

![The memory panel: every fact with its source and date](docs/img/cd-lite-memory.png)

Memories are facts in a local SQLite database, `data/cdlite.sqlite3`. Relative paths in the config, the database and the audit log (`logs/turns.jsonl`) included, are resolved against the folder containing the config file, not the folder you start from. There are three ways to add one, and each is labeled with its source:

- **Say it.** Say "remember that ...", "remember: ...", or in Spanish "recuerda que ...". She saves it before she answers, so that same reply already knows it. A note with **Undo** appears in the chat.
- **Pin it.** Click **Remember this** on any of your messages.
- **Teach it.** Type it into the memory panel.

Recall uses SQLite FTS5 with bm25 ranking, and falls back to word overlap when FTS5 is missing. The query is escaped so punctuation cannot break it. Recalled facts reach the model in an evidence block with their sources, and a reply that used them shows **Used N memories**. **Forget** deletes a fact permanently.

## Personas

![Persona presets and her instructions](docs/img/cd-lite-settings-persona.png)

**Settings > Persona** opens with a gallery of presets. Pick one, then edit her system prompt, greeting and style rules. **Save changes** applies them from her next reply, without a restart.

- Presets live in `personas/presets/*.yaml`. Add your own file there and it shows up in the gallery; its `title` and `tagline` label the card.
- The persona in use is `personas/sample.yaml`, the `persona_path` in `config.yaml`.
- Write `{name}` wherever her name goes. Her name comes from **Settings > Look**, so renaming her never means editing a prompt.

## Local Whisper

Typing works without any speech-to-text. To hear you on your own computer, run the installer again with the voice extra:

```sh
install.bat --voice        # Windows
./install.sh --voice       # macOS and Linux
```

Then download the model (large-v3-turbo, about 1.6 GB) from its card in **Settings > Voice > Your voice (ASR)**; a progress bar shows the download.

**Use a GPU if you have one.** On an NVIDIA card, install with `--voice-gpu` instead: it adds the CUDA 12 libraries (about 3 GB on disk). On the CPU, large-v3-turbo takes 10 to 15 seconds per spoken sentence on an 8-core desktop, which is too slow to talk to; the ASR card says so when it happens. Without a GPU, **Groq** (free key) is the fast way to talk to her.

## Privacy and security

- The server listens on `127.0.0.1` only. Every write and the chat socket need a per-session token, and requests from other hosts or origins are refused.
- API keys are kept in the Windows DPAPI store, or in the system keychain on macOS and Linux (`install.sh` adds the `keyring` extra for that). On a system with no keychain, keys live in memory until the app closes, and the app and `cd-lite doctor` say so. They never go into `config.yaml`, logs or HTTP responses, and known keys are scrubbed from log lines.
- Nothing leaves your computer except the requests you set up: chat goes to the brain you picked and audio to the speech services you picked. A screen snapshot is sent only while VISION is on, and only with a message you send.

## How a turn works

1. Your message is stored in SQLite. A "remember that ..." fact is saved first.
2. Memory recalls the facts that match your message.
3. The prompt is built from:
   - her persona, with her name;
   - her style rules;
   - an evidence block with the recalled facts and their sources (`Evidence: none` when there are none; evidence is never invented);
   - recent turns;
   - the screen snapshot, attached to your message, when VISION is on.
4. The brain streams the reply into the chat, and her voice starts on the first sentence.
5. The reply guard judges the finished reply. If it objects, a corrected reply replaces it and the reason goes to the audit log.
6. Her reply is stored, and a JSONL audit record is added to `logs/turns.jsonl`.

```mermaid
flowchart TD
    A[Your message] --> B[Store turn, save 'remember that' facts]
    B --> C[Recall facts with sources]
    C --> D[Persona + evidence + history + screen snapshot]
    D --> E[Brain streams the reply]
    E --> F[Voice and lip sync]
    E --> G[Reply guard]
    G --> H[Store reply and audit log]
```

## Guardrails

**Reply guard** (`cdlite/guards/reply.py`): checks every reply before it stands, with no model calls. It rejects a reply that:

- denies a capability the turn actually has;
- describes an image or screen when no snapshot was sent;
- claims an action ran when no matching tool succeeded.

It is a pure function, and its matching ignores accents and case. English only for now.

**Kernel guard** (`cdlite/guards/kernel.py`): core rules the agent cannot edit. The criteria in `kernel/criteria.toml` refuse writes to `kernel/**`, `cdlite/guards/**` and `.githooks/**`, and require an owner path for `personas/**`.

- Paths outside the project are refused.
- The strictest matching rule wins.
- Missing or invalid criteria fail closed.
- A SHA-256 digest over the refused-rule files can be recorded and verified.

```sh
python -m cdlite.guards.kernel --paths README.md personas/sample.yaml kernel/criteria.toml
# README.md: allowed
# personas/sample.yaml: requires_path (R-personas) - Persona changes only on the owner's request.
# kernel/criteria.toml: refused (R-kernel) - Kernel files are core rules the agent cannot edit.
# overall: refused
```

**Egress guard** (`cdlite/guards/egress.py`): blocks hidden routes out of the computer in commands the model asks to run. It never applies to your own scripts. It refuses:

- tunnel and proxy tools;
- proxy environment variables and `curl --proxy`;
- denied host suffixes;
- cloud metadata addresses.

Quoting and case tricks such as `n"g"rok` are caught too.

The kernel and egress guards protect the tools of the terminal agent described below. The web chat runs no tools.

## Terminal mode and doctor

The original terminal companion still ships. `cd-lite` starts a text REPL with the same persona, memory and guards, plus three tools: `remember`, `run_command` and `write_note`.

- REPL commands: `/remember <text>`, `/recall <query>`, `/forget <id>`, `/quit`.
- `cd-lite --once "hello"` runs a single turn.
- `cd-lite --face` adds a small face page beside the REPL.

Terminal mode reads its brain and voice from `config.yaml`. For a hosted API, put the key in the `CDLITE_API_KEY` environment variable, never in the file. For example, a free local Kokoro voice:

```yaml
voice:
  tts: "openai"
  tts_base_url: "http://127.0.0.1:8880/v1"
  tts_model: "kokoro"
  tts_voice: "af_heart"
```

`cd-lite doctor` checks your setup in order: Python, the config, the model server and model, the voice server, Whisper and an input device, and the port. It prints one line per check, `OK` or `FIX` with the fix, and never prints a key.

## Project layout

```text
cdlite/
  __main__.py      CLI: serve, doctor, the REPL, --once, --face
  server/app.py    Web server: settings, keys, models, memory, personas, chat socket, speech
  web/             The page (plain ES modules, no build step): stage, avatar, voice, chat, settings
  providers.py     Catalog of brains, voices and listeners
  settings.py      The app section of config.yaml
  secrets.py       Key store: DPAPI on Windows, keyring elsewhere, never stored in clear
  agent.py         Turn loop and audit log
  memory.py        SQLite turns and facts, FTS5 recall
  persona.py       Persona loader
  guards/          Reply, kernel and egress guards
  voice/           Whisper, TTS clients and audio for terminal mode
  face/            Face page for terminal mode
personas/
  sample.yaml      The persona in use
  presets/         Presets shown in Settings > Persona
kernel/criteria.toml
install.bat, install.sh, start.bat, start.sh
tests/
docs/
```

## Running tests

The tests run offline against fakes and make no network calls.

```sh
pip install -e .[dev]
python -m pytest -q -p no:cacheprovider
```

## Roadmap

- Interrupt her by voice: talk over her to cut her off.
- Hybrid BM25 + dense recall.
- A coding companion built on the same guards.

## Credits

- [three.js](https://threejs.org/) and [three-vrm](https://github.com/pixiv/three-vrm) for the avatar (licenses in `cdlite/web/vendor/`).
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) for local speech-to-text.
- SQLite FTS5 for full-text recall.

## About this release

CD Lite is the public proof of concept of a larger private research runtime. This repository contains only the system described above.

## License

Apache-2.0. See `LICENSE` and `NOTICE`.
