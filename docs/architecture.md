# Cyberdaemon Lite architecture

Cyberdaemon Lite (CD Lite) has two front ends over one core: the web app
that most people use (`cd-lite serve`), and the original terminal companion
(`cd-lite`). Both share the persona, the SQLite memory with provenance and
the deterministic guards. The guards make no model calls.

## The web app

```mermaid
flowchart LR
    subgraph Browser["Browser tab (cdlite/web, no build step)"]
        P[Stage: VRM avatar, gaze, lip sync]
        C[Chat, memory panel, settings]
        V[Voice: hands-free, push-to-talk, playback]
    end
    subgraph Server["cd-lite serve on 127.0.0.1 (cdlite/server/app.py)"]
        API[REST: settings, keys, models, memory, personas, stt, tts]
        WS[WebSocket /ws: one turn at a time]
        S[(Key store: DPAPI or keyring)]
        M[(SQLite: turns and facts)]
    end
    B[Brain: local server or cloud API]
    T[Speech services: Whisper, Groq, OpenAI, Fish, Kokoro]
    C -->|user_text, optional screen frame| WS
    WS -->|delta, done, remembered| C
    C --> API
    V --> API
    API --> S
    API --> T
    WS --> M
    WS --> B
```

- Every write and the socket need the per-session token from the page;
  the host and origin are checked on every request.
- A turn: store the message, save a "remember that ..." fact, recall facts,
  build the prompt (persona, style rules, evidence with sources, recent
  turns, an optional screen frame), stream the reply, judge it with the reply
  guard, store it, append the audit record.
- Settings live in the `app:` section of `config.yaml`; keys never do.

## The terminal companion

```mermaid
flowchart TD
    A[User text] --> B[Store user turn]
    B --> C[Recall facts from SQLite]
    C --> D[Build messages: persona, style, evidence, history]
    D --> E[Call OpenAI-compatible model]
    E --> F{Tool calls?}
    F -- yes, up to 3 rounds --> G[Run guarded tools]
    G --> E
    F -- no --> H[Reply guard verdict]
    H --> I{Allowed?}
    I -- no --> J[Use replacement, log reason]
    I -- yes --> K[Store assistant turn]
    J --> K
    K --> L[JSONL audit log]
```

## Modules

- `cdlite/server/app.py`: the web server, its REST routes and the chat socket.
- `cdlite/web/`: the page. `app.js` (chat, settings, voice wiring), `avatar.js` (VRM, gaze, framing), `stage.js`, `visemes.js`, `duplex.js` and `holdtotalk.js`.
- `cdlite/providers.py`: the catalog of brains, voices and listeners.
- `cdlite/settings.py`: the `app:` section of `config.yaml`.
- `cdlite/secrets.py`: the key store and log redaction.
- `cdlite/config.py`: YAML config and the terminal mode key from `CDLITE_API_KEY`.
- `cdlite/persona.py`: persona loading and validation.
- `cdlite/memory.py`: turns and facts in SQLite, with FTS5 recall when available.
- `cdlite/agent.py`: the terminal turn loop and the audit log.
- `cdlite/llm.py`: chat completions over `urllib` for terminal mode.
- `cdlite/tools.py`: `run_command`, `write_note` and `remember` for terminal mode.
- `cdlite/doctor.py`: the `cd-lite doctor` checks.
- `cdlite/face/`: the small face page beside the terminal REPL.
- `cdlite/voice/`: Whisper, TTS and push-to-talk audio for terminal mode.
- `cdlite/guards/`: the kernel, egress and reply guards.

## Boundaries

The egress guard applies only to commands and programs the model asked to
run, never to the user's own scripts. The kernel guard refuses agent writes
to core paths. The reply guard is a pure function of the reply text and the
facts of the current turn, including whether a screen frame was sent.

On Python 3.10 the kernel criteria TOML subset is read by a small built-in
parser in `kernel.py`; on 3.11 and later it uses `tomllib`.
