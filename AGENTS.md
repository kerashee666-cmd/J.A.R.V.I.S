# Rules for coding agents working on JARVIS

The built-in coding agent (`actions/dev_agent.py`) reads this file before every
change it makes to this project, and so should any other agent or contributor.
Each rule below exists because breaking it produced code that looked right,
passed a syntax check and did nothing when used.

## How the app runs

- `main.py` holds the voice session on an asyncio event loop in a background
  thread. The window — the `gui/` package, built by `ui.py` — lives on the
  **Qt main thread**.
- Tools — `actions/*.py` and `plugins/*.py` — run on **worker threads**, never
  on the Qt main thread.
- There is exactly **one** `QApplication`, created by `ui.py`.
- Long work the user asks for in the background — research, drafting — is the
  task engine's job (`core/tasks/`, agents in `agents/*.md`), not a plugin's.

## Threading: the rule that breaks most generated code

Code in `actions/` and `plugins/` must **never create or touch a Qt widget**.
That means no `QApplication`, `QWidget`, `QMainWindow`, `QDialog`, `QThread` or
anything else from `PyQt6.QtWidgets` or `PyQt6.QtGui`. Creating a widget from a
worker thread prints `QObject::setParent: Cannot set parent, new parent is in a
different thread` and nothing appears on screen.

To show something, call the **thread-safe methods on `player`** (the `JarvisUI`
object passed to every tool). They hand the work to the Qt thread for you. The
current list, with signatures, is appended below this file by the coding agent
automatically. The ones plugins usually need:

| Need | Call |
|---|---|
| A line in the activity log | `player.write_log("text")` |
| Text in the panel under the head | `player.show_content(title, text)` |
| A quiz the user answers on screen | `player.show_quiz(topic, questions, grade=None)` |
| A structured review | `player.show_review(title, summary, findings)` |
| Play a video in the HUD | `player.show_video(path_or_url, title)` |
| A generated visualization on the central stage | `player.show_visualization(title, project_id)` |
| A screen plan running, with its progress | `player.show_plan(plan)` |

`show_quiz` takes `questions` as a list of dicts:
`{"question": str, "options": [str, ...] (empty list for a typed answer),
"answer": str, "note": str (shown after answering, optional)}`.
`grade(question, given) -> True | False | None` is optional; `None` means
"let the assistant judge this answer". The user answers at their own pace and
the result comes back to the conversation by itself — `run()` returns at once.

Do **not** start a separate GUI program (`subprocess` running a PyQt script)
to work around this rule. It hides every error from the user, and the app
already has a screen for it.

## Plugins

A plugin is one file `plugins/<name>.py` (no leading underscore) with:

- `PLUGIN = {"name": ..., "description": ..., "parameters": {"type": "OBJECT", ...}}`
- `def run(parameters: dict, player=None, session_memory=None) -> str`

`run()` must:

- return a **short string** — the assistant turns it into speech;
- **never raise** — catch errors and return a sentence saying what went wrong;
- return **within a few seconds** — put slow work on a `threading.Thread`
  and show its result through `player` when it is done;
- treat `player` as possibly `None` (tests and the phone dashboard).

Helper modules may live beside it with a leading underscore
(`plugins/_helper.py`); the loader skips those. See `plugins/_template.py`.

A new plugin is **enabled automatically** the moment its file exists — nothing
needs to be registered or switched on. Never edit `config/api_keys.json` to
"enable" one; that file holds the user's API keys and settings.

## Asking a model for something

Always go through `core.gemini` — it has deadlines, a fallback ladder and the
user's chosen provider:

```python
from core import gemini
text = gemini.text(prompt, tier=gemini.FAST)       # short answers
data = gemini.as_json(prompt, tier=gemini.SMART)    # structured, may return None
```

Every call can fail or return `None`. Code must handle that — for example with
a small built-in fallback — instead of crashing.

## The Live conversation

The voice session is the one thing that must never be broken by a field the
server happens not to accept. When you touch the Live setup, when you touch
`core/gemini.py`

- **A Live model that refuses part of the setup does not refuse the
  CONNECTION.** The socket opens, the app says "JARVIS online", and then
  every turn is answered with a WebSocket close of **1007 "Precondition
  check failed"**. The conversation never starts, and the app reconnects
  into the same broken setup forever. What each model accepts is measured
  in `core/gemini.py` (`LIVE_MODEL_LIMITS`) — extend that table when you
  learn something new, and build the setup from it.
- **A 1007 is not a bad API key.** The key has its own message
  (`core.gemini.is_key_error`). Reading a refused setup as a refused key
  makes the app ask a user with a good key to re-enter it, for ever.
- **The chosen voice is a setting.** A model that cannot take a prebuilt
  voice is skipped while one that can is available; if none can, the voice
  is dropped and the user is told.
- **See through the exception group.** The session's tasks live in a
  `TaskGroup`, so the exception that reaches the connect loop is a group.
  `main._error_text()` flattens it; every check in the failure path has to
  read the real cause through it.

## Changing the window (`gui/`)

- The window is the `gui/` package: `window.py` (MainWindow — columns, drawers,
  content panel), `widgets.py`, `overlays.py`, `providers_panel.py`, `hud.py`.
  `ui.py` keeps only `JarvisUI` and re-exports every older name.
- Widgets are created and changed only on the Qt thread.
- To let other threads trigger a change: add a `pyqtSignal` to `MainWindow` in
  `gui/window.py`, connect it to a slot in its `__init__`, and add a thin public
  method on `JarvisUI` in `ui.py` that only emits the signal. `show_content` /
  `_content_sig` / `_show_content` is the pattern to copy.
- Colours come from the `C` palette in `gui/theme.py`; stylesheets use only its
  hex values, so the live re-theme can repaint them. Fonts come from
  `gui/style.py` — `hud_font(size)`, `mono_font(size)`, `px_font(px)` — never a
  hard-coded family.

## The agency core (`core/agency.py`, `core/safety.py`, `core/context.py`)

JARVIS can read the screen and act on it by NAME. When you touch anything here:

- `core/safety.py` is the FLOOR: no typing into a secret field except through
  the vault's bound fill (`safety.check_secret_fill`), no acting on the
  assistant's own window, no destruction without a confirmation. It has no
  switches and must not grow any. Every action goes through it.
- A NAME is the handle, never a rectangle. Resolve the name against a FRESH
  reading (`core/screenview.look()`) immediately before acting; a rectangle
  captured earlier points at whatever is there now.
- A name that matches several controls is a QUESTION (`outcome.ask` with the
  candidates), not a guess. Nothing is clicked while it is outstanding, and
  no second reading may turn the question into an answer: the picture-rung
  re-read happens only when a name matched NOTHING at all.
- An action is `done` only when the screen showed it (`core/outcome.py`).
  Everything else is `unverified`, which the model is forbidden to round off
  into a success.
- `core/context.py` keeps a recency store (`memory/context.json`): the PATHS
  of what was touched, never what is inside them. The file actions feed it
  (`actions/file_controller.py` calls `context.note_touched`), and
  `file_controller(action="resolve")` turns "the physics project" into a real
  path. One clear answer is returned; two plausible ones are a question for the
  user, never a guess.
- `core/agency.py` and `core/context.py` are Qt-free and live in `core/`.
  Reach the UI only through `player` and signals.
- `tools/agency_bench.py` is the acceptance bench and drives real windows it
  creates itself. `tests/test_safety.py`, `tests/test_agency.py` and
  `tests/test_context.py` cover the rules. Use them instead of guessing.

## The being (`core/autonomy.py`, `core/perception.py`, `core/inference.py`)

JARVIS acts on its own now, and the envelope that allows it lives in code.
When you touch anything here:

- `core/autonomy.py` is the ENVELOPE. It has five classes — A inert, B
  effectful but local, C always confirm, D never, S secret — and **no
  prompt, model or config may widen a class**. Configuration may only
  tighten it. A class that needs to change changes in the classifier, in
  code.
- The MODEL may speak and may ask. It may never act. The model pass in
  `core/inference.py` is parsed to exactly three answers (`nothing`,
  `say:`, `ask:`); anything else is nothing. A DETECTOR — code — decides
  what happened and binds the act to what it observed: window handle,
  process, title, control name. The bound words must be carried in the
  intent's fields *and* its payload, because the classifier reads them from
  there.
- Everything shown to the user about an act is written BY CODE from the step
  (`Intent.summary()`), never by the model. An injected page must not be
  able to describe what is about to happen.
- Screen text is UNTRUSTED. Every title, control name and value passes
  through `core/redact.py` before it is captured, OCR'd, logged, spoken or
  sent to a model. Do not add a path that reads the screen without it.
- A SECRET never travels through the model. It comes from
  `core/secrets_vault.py` (DPAPI; bound to app + window class + origin),
  is typed with `core/screenact.type_unicode()` — never the clipboard,
  never a key-press fallback — and is never submitted, spoken, logged or
  audited. `safety.check_secret_fill()` is the only way in.
- **A background thread must not touch COM.** A UI Automation read on a
  worker thread creates comtypes objects whose `Release()` can run later on
  another thread, in an apartment that was never initialised; on this
  machine that has taken the whole process down with an access violation.
  The perception sampler's focused-control read is therefore plain Win32
  (`GetGUIThreadInfo`, the class name, the `ES_PASSWORD` style bit).
  `screenview.focused_element()` and `look()` still use UIA and are for
  the agent's own turns.
- `core/inference.py` imports `core.gemini` at MODULE level, on purpose:
  `core.gemini` pulls in asyncio and ssl, and a late first import of those
  can trigger a collection that releases another thread's COM objects. The
  model pass runs on the sampler thread, so a lazy import there is the worst
  possible place for it.
- **Fail closed.** An act that cannot be written to the append-only audit
  log (`memory/audit.jsonl`) does not happen. The kill switch
  (`memory/kill_switch.json`) persists across restarts, and "stand down" by
  voice engages it. Shadow mode is the default: the pipeline runs, the
  machine is untouched, and nothing is said.
- Graduation is per intent class, never global: at least 200 labelled
  intents, a Wilson 95% upper bound under 2%, and an unlabelled intent
  counts as an error (`autonomy.record_outcome`, `autonomy.graduation`).
- The elevated helper (`tools/elevated_helper.py`) is reached only through
  `core/elevated.py`, only over the ACL'd named pipe, only with the
  per-session token, and only for the named operations in its allow-list.
  Ambient acts are never elevated.
- The helper's token is DERIVED from the user's SID and the session id, not
  minted at random: the task starts the helper at logon and the app starts
  later, so the two halves have to arrive at the same pipe name on their
  own. One pipe instance stays open and is reset with
  `DisconnectNamedPipe`; a client that opens the pipe and says nothing is
  not answered.
- `tools/perception_bench.py` is the acceptance bench for the being and
  `tools/agency_bench.py` for the agency core. Both drive real windows they
  create themselves. Use them instead of guessing.
- `tools/acceptance.py` runs the whole thing in one command — the suite,
  both benches, and (with `--live`) a real conversation. Each test module
  runs in its own process: the whole set in one interpreter takes the
  process down, so isolation is the only honest way to run it.
- `tools/live_check.py` answers one question — does the live session the
  app is about to open actually hold a turn — and names the model, the API
  version and the setup it used.

## The visualization workbench (`core/visualization/`)

JARVIS writes the code for a visualization and runs it in an isolated
browser on the central stage. When you touch anything here:

- `core/visualization/` must stay free of Qt. A test asserts it. The Qt
  surface is `gui/visualization_panel.py` and is reached only through
  signals.
- The drawing is `core/visualization/static/vendor/jarvis-three-kit.js`
  and `jarvis-workbench.js`. A generated scene uses the kit and makes no
  renderer, camera or light of its own. If you add a command, add it to
  the kit's `STANDARD_COMMANDS` **and** to `COMMAND_VOCABULARY` in
  `core/visualization/bridge.py`; a test checks that the two agree.
- A scene that reports numbers must say where they came from:
  `measured`, `derived` or `illustrative`. Never present an invented
  number as measured.
- `tools/visualization_bench.py` is the acceptance bench and
  `tools/visualization_shot.py` renders one scene and writes a picture.
  Use them instead of guessing what a change looks like.
- **The scene is written by the coding provider** — the service under
  ENGINE & PROVIDERS → CODING, read through
  `memory.config_manager.get_coding_provider()` — with the Gemini ladder
  behind it. Do not hard-code a model, and do not read a key from
  anywhere but `config/api_keys.json`. `tools/visualization_provider_check.py`
  says which service will write the next scene and can ask it one real
  question.

## General

- Never send a child process's output to `DEVNULL` without logging it, and
  never report success without checking that the thing actually happened.
- Settings and keys live in `config/api_keys.json` through
  `memory/config_manager.py`; never write that file directly.
- Keep to the libraries already in `requirements.txt`.
