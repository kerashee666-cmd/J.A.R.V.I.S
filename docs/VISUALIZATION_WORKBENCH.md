# The Visualization Workbench

JARVIS writes the code, a sandbox runs it, and the result lands on the HUD.

Most requests are written for the request by a model. The inline-four car
engine is a prepared exception: its bundled Three.js scene opens without
model generation, and is installed into the user's saved-project store on
first use. When the owner asks for a working jet engine, a model writes the
HTML, the CSS and the JavaScript for that request, at that moment, and the
workbench runs it in an isolated browser on the central stage. When the owner then says
"rotate it", "isolate the compressor" or "make the turbine transparent",
the request is carried into the scene that is already running, so the scene
keeps its state and the user's own adjustments survive.

The prepared engine supports a reliable recording sequence: "visualize an
engine" opens it, "expand it" sends the standard exploded-view command, and
"show me the third cylinder" isolates and focuses that cylinder's working
piston/rod, valves, spark plug, fuel-air charge, combustion and exhaust-gas
animation. The cycle is deliberately slow and illustrative, not a measured
simulation of a specific production engine.

This document is the design: what it is built from, how it runs, what it
refuses to do, and how it is tested.

---

## 1. The technology stack

| Part | What it is | Why this one |
|---|---|---|
| Language | Python 3.13 | The app is Python. No second runtime to ship. |
| Window | PyQt6 6.12.1 (already a dependency) | The HUD, the stage, the panels. |
| Browser | Playwright 1.65.3 + its bundled Chromium | Already a dependency for browser_control. No new install. |
| 3D | three.js r160.1, vendored | The only way to show a machine as an object. |
| Physics | matter-js 0.19.0, vendored | Rigid bodies, collisions, constraints. |
| 2D generative | p5.js 1.9.4, vendored | Vector fields, particles, noise. |
| Charts | plotly.js 2.29.1 (basic), vendored | Axes, traces, live telemetry. |
| Diagrams | cytoscape.js 3.30.2, vendored | Node graphs, circuits, dependencies. |
| Model | core.gemini (SMART tier) | Deadlines, a provider ladder, the user's own engine. |

Everything the browser loads is served from the workbench's own folder.
There is no CDN anywhere in the path, so a visualization works with the
network unplugged and cannot phone anywhere even by accident.

### Why not QtWebEngine

The obvious way to embed a browser in a Qt app is `QWebEngineView`.
On this machine it cannot be used: `PyQt6-Qt6 6.12.1` cannot host
`PyQt6-WebEngine-Qt6 6.140.0`, and the process dies with
`0xC0000409` (STATUS_STACK_BUFFER_OVERRUN) the moment
`QWebEngineProfile.defaultProfile()` is called. The packages were
installed, measured and removed again. Chromium by Playwright is a
separate process anyway, which is what the isolation model wants, so the
substitution turned out to be the better shape rather than the lesser one.

### The one honest cost

A browser in another process means the picture has to travel: Chromium
composites a frame, encodes it as JPEG, and it is carried over a socket to
a Qt widget that decodes and paints it. Measured on the target machine
(Ryzen 3 5425U, integrated Radeon), that gives **25-30 frames a second**
at 1280x720, not 60. The interaction still feels direct - one frame is
about 40 ms - but it is a video feed, not a native surface. A future
`QWebEngineView` surface would remove that ceiling, and the
surface layer is written so one could be dropped in behind it.

---

## 2. The runtime architecture

``
    JARVIS (Qt thread)                  worker process (Chromium)
    ------------------                   ------------------------
    actions/visualize.py
        |  generate code                 HTTP  127.0.0.1:<p>  serves the
        v                                 project, /vendor and the bridge
    core/visualization/
      generator.py  -> project.json
      validator.py  -> read the code
      project.py    -> files on disk
      runtime.py    <---- control socket (JSON lines, both ways) --->
        |               commands down: rotate, isolate, setOpacity...
        |            <-> events up: ready, state, log, error
        |
        +---- frame socket (length-prefixed JPEG) <---- screencast frames
        |
    gui/visualization_panel.py
        QTimer (40 ms) -> QImage -> paint
``

Three loopback sockets, all opened by the worker on ephemeral ports and
all announced in a handshake line the worker prints as its first output:

| Channel | Carries | Direction |
|---|---|---|
| control | newline-delimited JSON | both ways |
| frames | 4-byte magic + length + JPEG | worker to host |
| http | the project's own files | worker to browser |

The worker is started as its own process:

``
python -m core.visualization.worker --project <folder> --token <hex>
``

It prints one handshake line - the two port numbers, the HTTP port and the
token - and the host connects. The host's first control message must carry
the same token, so a process that guesses a port cannot drive the runtime.
The worker's stdout is piped and every line is logged, never discarded.

The host holds the newest picture in a queue of four. When the consumer is
behind, the oldest picture is dropped: what matters is the newest frame,
not every frame.

---

## 3. The code-generation workflow

1. **The request arrives** at `actions/visualize.py`, on a worker
   thread. The tool returns at once; model calls are slow and the
   conversation must not wait for them. The prepared inline-four is opened
   directly; other new scenes proceed to generation.
2. **The engine is chosen** by `choose_engine()` - the words in
   the request are matched against each engine's tags. "3d", "engine",
   "machine", "molecule" pick three.js; "chart", "telemetry", "axis" pick
   Plotly; and so on. With nothing to go on, Canvas 2D is chosen, because
   it always works and needs no library at all.
3. **The prompt is built** by `_build_prompt()`. It states the
   request, the engine and exactly how to load it, the page contract, the
   whole command vocabulary, the rules, and the answer format.
4. **The model is asked** through `core.gemini.call()`, SMART tier,
   with the coding provider in front and the Gemini ladder behind it.
   The deadline is 180 seconds for Gemini and 240 for a code model,
   because a scene is a few hundred lines rather than a sentence. See
   section 12.
5. **The answer is parsed** by `_extract_files()`, which tolerates
   a bare JSON object, a fenced block, or JSON with commentary around it.
6. **The code is read** by `validate_project()`. Anything that
   reaches for the filesystem, the shell, a socket, the network, a cookie,
   the clipboard, the location, an iframe or dynamic code is refused, with
   the reason.
7. **The model is asked again**, once, with the complaints quoted back at
   it.
8. **The project is saved** to `%LOCALAPPDATA%/Mark-LVIII/visualizations/<id>`
   and the runtime is started on it.
9. **The result is looked at.** The scene is run, the picture is measured,
   the scene is measured, and the log is read. If something is visibly
   wrong, the model is asked to fix it once, with the findings and the
   picture in front of it, and the better of the two attempts is kept.
   This is `core/visualization/pipeline.py`, and it is described in
   section 10.

### The page contract

Every generated page publishes the same four things, which is what makes a
scene JARVIS has never seen before drivable:

``
jarvis.ready()              once, when the scene is on screen
jarvis.on(name, fn)         handle one command
jarvis.set({ ... })         publish the state
jarvis.log(text) / jarvis.error(text)
``

and the state has four parts - `scene` (one entry per object,
each with a stable id), `telemetry` (the live numbers),
`params` (the sliders) and `status` (one line). An
optional fifth, `camera`, carries the view so it can be put back.

### The command vocabulary

Twenty-eight commands, all optional, all ignored by a page that has no use
for them:

``
rotate  orbit  zoom  resetCamera  focus  isolate  showAll
setOpacity  highlight  setLabel  setLabels  setParam  setParams
step  play  pause  toggleField  setCamera  compare
explode  section  select  setVisible  quality  measure  reset
``

This is the vocabulary that makes the workbench *persistent*. "Rotate the
engine", "isolate the compressor", "show the airflow", "add labels",
"make the turbine transparent" and "compare both configurations" are all
sent into the running scene as commands. The scene is not rebuilt, so
nothing about it is lost.

The last seven are the engineering ones, and they are the reason a
visualization can be *worked on* rather than merely watched:

| Command | What it does to the live scene |
|---|---|
| `explode` | pulls the assembly apart along each part's own axis |
| `section` | cuts the model open with a clipping plane, on any axis |
| `select` | picks a part and lights it |
| `setVisible` | shows or hides one part |
| `quality` | low, medium or high, with the scene adapting itself |
| `measure` | dimension lines between two points, with the distance on them |
| `reset` | puts the camera, the explosion, the cut and the selection back |

All seven are answered by the shared kit rather than by the generated
page, so a scene gets them whether or not the model wrote them.

---

## 4. Execution and isolation

Generated code is written by a model and then run. The rules are blunt,
because a visualization is a picture and a set of controls, and there is
no honest reason for it to open a socket.

**Four walls, in order of how early they act.**

1. **The static validator** reads the files before they run. Refused:
   `eval`, `new Function`, `document.cookie`,
   `window.open`, the clipboard, the location, the camera,
   `process.env`, `require`, `importScripts`,
   XMLHttpRequest, WebSocket, EventSource, indexedDB, iframes and
   postMessage. Refused too: any absolute URL, any protocol-relative URL,
   and any script, stylesheet, picture or frame whose source is outside
   the workbench.
2. **The process boundary.** The page runs in a Chromium this app started,
   in a process of its own. It has no handle on JARVIS's memory, its
   files, its keys or its shell.
3. **The browser's own network policy.** Every request the page makes is
   checked against the workbench's own origin, and anything else is
   aborted inside Chromium. This holds even if the validator missed
   something, and it holds even if the generated code deliberately tried.
4. **The token.** The control socket refuses anything that does not
   present the token the worker was started with.

**Resource limits.**

| Limit | Value | Where |
|---|---|---|
| JavaScript heap | 256 MB | `--js-flags=--max-old-space-size=256` |
| Renderer processes | 1 | `--renderer-process-limit=1` |
| Browser startup | 45 s | host handshake timeout |
| Page load | 25 s | worker |
| Socket connect | 15 s | host |
| Model call | 180 s | core.gemini |
| Frames in flight | 4 | host queue, oldest dropped |

Chromium is also started with background networking, sync, extensions,
component updates and phishing detection all switched off, and with the
audio muted. Nothing idles in memory.

**Recovery.** If the worker dies, the host marks the state as an error and
names the reason. If the page throws, the error is forwarded to the
activity log and the page keeps running - a scene that cannot find a
command it was sent ignores that command rather than dying.

---

## 5. Scene lifecycle and state management

``
  build            generate -> validate -> save -> start worker -> show
    |
    v
  running          the page publishes state; commands go in
    |
    +-- change by command      rotate, isolate, setOpacity, setParam...
    |                          the scene is untouched
    |
    +-- change needing code    generate a revision -> reload the page
    |                          -> restore sliders, camera, isolation, opacity
    |
    +-- stop                   the worker goes, its resources with it
``

The distinction in the middle is the whole point. `_intent()`
decides whether a request can be carried by a command. "Make the turbine
transparent" is: find the object called "turbine" in the scene, send
`setOpacity`. The scene does not restart, so the rotation the user
had already applied is still applied.

A project is also reusable. The files on disk are the visualization, so
"show the jet engine again" runs the saved project with no model call and
no new code. Nothing is written twice, and a scene built yesterday still
opens today. `store.list()` is the library: delete removes a project, and
a running project is stopped before its folder goes.

When a request genuinely needs new code - a second combustion chamber, a
different physical model - the code is written again and the page reloads.
That would throw the scene away, so before it reloads the runtime takes a
snapshot: the sliders, the camera, which part was isolated, and every
faded part. When the new page reports that it is up, the snapshot is put
back. The live check proves this: after a rebuild the throttle is still
0.25 and the turbine is still the only visible part.

---

## 6. HUD integration

The central stage keeps one widget tree, and the visualization joins it
as one more page - the same way the camera, the video, the content panel
and the quiz are pages of the same `QStackedWidget`.

`gui/visualization_panel.py` holds three widgets:

- `VisualizationSurface` - the picture. It paints the newest
  frame scaled into the space it has, forwards mouse, wheel and key
  events into the page's own coordinate space, and tells the runtime how
  big it is so the page lays itself out for the space it will be shown in.
- `VisualizationTelemetryPanel` - the instruments down the side:
  the live numbers, the sliders as real sliders, and the objects in the
  scene, each one a button that isolates it.
- `VisualizationStage` - the two of them side by side, which is
  the shape an instrument panel has: a large display and a narrow column of
  readouts.

The panel is a stage element, so the existing spatial machinery gives it
for free: it appears in the stage selector, it can be tiled with the other
surfaces for a split view, floated, pinned and docked. No new arrangement
code was written.

Nothing in `core/visualization/` imports Qt, and there is a test
that says so. The frames and the state are pulled by a `QTimer`
on the Qt thread, so no widget is ever touched from a worker thread, and
no signal is needed for the picture.

---

## 7. Testing strategy

**Unit tests** - `tests/test_visualization.py`, 55 tests, no
browser and no model:

- the validator refuses each forbidden thing, and lets a legitimate
  drawing target through
- the registry picks the right engine and falls back correctly
- the generator parses every shape of answer a model might return, refuses
  bad code, asks again, and saves a good project
- the prompt never names a forbidden API itself
- the project store round-trips, and refuses an unsafe id
- the wire protocol round-trips, and a partial frame is not handed over
- the snapshot keeps the sliders, the camera, the isolation and the
  faded parts - the things that must survive a rebuild
- the change-request matcher turns "make the turbine transparent" into
  the right command on the right object
- importing the workbench does not load Qt

**End to end** - `tools/visualization_live_check.py` runs a real
Chromium against a real page and checks eighteen things: the runtime
starts, a picture arrives, the page reports its scene, each command
reaches the scene, the sliders and the isolation survive a rebuild, a
saved project reopens without being generated again, the pictures keep
coming, and the runtime stops cleanly. It prints the renderer it got, so
a driver change is visible.

**The second milestone** - `tests/test_visualization_v2.py`, 42 tests,
still no browser and no model:

- the kit answers every command in the vocabulary, and owns the renderer,
  the lights, the shadows, the environment and the quality presets
- the fixtures are valid projects, use the workbench, and start the scene
- the picture measure says a blank picture is blank
- the diagnosis finds a scene with no parts, no hierarchy, no numbers, a
  hidden part, a slow scene, too many draw calls, or an error in the log
- the new commands are matched from the owner's own words
- the prompt still asks for parts, for honest numbers and for a kit, and
  still refuses a single enormous file

**The acceptance bench** - `tools/visualization_bench.py` runs the five
acceptance cases against real Chromium and measures the result. It is
described in section 11.

``
python tools\visualization_live_check.py
python tools\visualization_live_check.py --generate "a working jet engine"
``

---

## 8. Implementation milestones

| # | Milestone | State |
|---|---|---|
| M1 | Wire protocol, project store, engine registry, validator | done |
| M2 | The generator - JARVIS writing the code, with the retry | done |
| M3 | The isolated runtime - worker, host, frames, commands, limits | done |
| M4 | The vendored engines and the page contract | done |
| M5 | The HUD surface and the instrument column | done |
| M6 | The tool the assistant calls, and the change path | done |
| M7 | A library of saved projects the owner can reopen | done |
| M8 | The shared kit - real geometry, PBR, shadows, hierarchy | done |
| M9 | The engineering commands - explode, section, select, quality | done |
| M10 | The pipeline - write it, run it, look at it, fix it | done |
| M11 | The acceptance bench, and the comparison with the first build | done |
| M12 | Multiple live visualizations side by side, sharing one browser | next |
| M13 | A native QtWebEngine surface, if the Qt version ever allows it | later |

M12 is the smallest useful next step: only one visualization can be live
at a time, though several can be saved and opened in turn.

---

## 9. The shared kit

The first milestone made the workbench *work*: the model wrote code, it
ran, the owner could turn it. What it did not make was the workbench
*look* like anything. The reason is worth stating plainly, because it
decided the whole second milestone.

A model asked for "a jet engine" writes what it has written a thousand
times: a cylinder here, a box there, an ambient light and a directional
light, and a camera at a fixed distance. Every generated scene rediscovers
the same small set of decisions, and every one of them lands on the wrong
side of "looks primitive". The measurements in section 11 show it: the
first implementation's car engine was three objects - a box, a cylinder
and a group of cylinders - and the picture of it had a focus measure of
39.6 against 391.6 for the same subject done properly.

So the answer was not a better prompt. It was to stop asking the model
for those decisions at all.

```
core/visualization/static/vendor/jarvis-three-kit.js     the drawing
core/visualization/static/vendor/jarvis-workbench.js     what it means
```

**The kit** owns the renderer and everything that makes a picture look
like metal: antialiasing, soft shadow maps, ACES tone mapping, sRGB
output, an environment map for reflections, a key light with a rim and a
fill, a ground that catches the shadow and a grid to sit on. It frames
the camera by the *projected extents* of the assembly rather than by a
bounding sphere, so a long thin machine fills the frame instead of
sitting small in the middle of it.

It also owns the geometry vocabulary a machine is made of:

```
bevelBox  latheProfile  chamferedCylinder  ring  disc  shaft  pipe
gear  boltCircle  rivetField  finnedCylinder  bladeGeometry  bladeRing
bladeStage  combustorCan  piston  connectingRod  crankshaft
cylinderHead  valve  flange
```

`gear()` extrudes a real tooth profile; `boltCircle()` and
`rivetField()` are one instanced mesh each, so a hundred bolts cost one
draw call; `finnedCylinder()` does the same for cooling fins. The
materials are shared and cached, so the same steel asked for twice is one
material, and changing one part's opacity does not fade every other part
made of the same metal - the kit clones the materials it owns for that
part alone.

**The workbench** owns the assembly and what can be done to it: a tree of
named parts with parent-relative transforms, an exploded view, a section
view, raycast selection with a highlight, labels that follow their parts
and move apart when they would overlap, a measurement tool, and the
quality presets with automatic adaptation - if the frame rate falls, the
renderer drops a preset; when it recovers, it climbs back.

A generated page is now short. It says what the machine is made of, where
the parts sit, and what moves. Everything else is already there.

## 10. Writing it, running it, looking at it, fixing it

A model asked once will hand back something that works and something that
looks right, and it will not tell you which one it managed. The pipeline
in `core/visualization/pipeline.py` closes that loop:

```
1. the model writes the scene
2. the code is validated
3. the scene is run in the workbench's own browser
4. the result is INSPECTED
5. if something is visibly wrong, the model is asked to fix it, once
6. the better of the two attempts is kept
```

The inspection is deliberately objective. A model asked to judge its own
work agrees with itself. These are not opinions:

| What is measured | How |
|---|---|
| detail in the picture | the variance of an edge map - a soft picture scores low |
| whether anything is there | the triangle count against the part count |
| whether it is too heavy | the draw-call count (450 is the ceiling) |
| whether it is running | the frame rate (20 a second is the floor) |
| whether it is a machine | the depth of the hierarchy |
| whether it is honest | there must be numbers, and they must be marked |
| whether anything is wrong | the error log |

The findings go back to the model as text. When the provider can read
images, the screenshot goes with them; when it cannot, the repair still
happens on the text alone. The repair is asked for **once** - a second
round is not worth the time - and the better of the two scenes is the one
that stays.

Two rules keep the numbers honest, because a simulation that invents its
own telemetry is worse than no simulation:

- every number carries a kind: `measured` for something the renderer
  actually measured, `derived` for something computed from the
  simulation's own state, `illustrative` for something plausible that
  was not measured at all.
- the scene's state survives a rebuild. When a request needs new code,
  the sliders, the camera, the isolation and the faded parts are taken
  before the page goes away and put back when the new one is up.

## 11. The acceptance bench

`tools/visualization_bench.py` runs the five acceptance cases against
real Chromium on this machine and measures the result. Everything below
was measured there; nothing is mocked and nothing is estimated.

**The machine.** Windows 10 build 19045, AMD64 Family 25 Model 80
(Zen 3, four cores), 7.4 GB of RAM, Python 3.13.17. The renderer was
ANGLE over Direct3D 11 on the AMD Radeon (0x000015E7).

**The five cases.** The focus measure is the variance of an edge map: a
higher number means more edges in the picture, which means more detail.

| Case | Parts | Tree | Triangles | Draw calls | fps | Focus | Memory |
|---|---|---|---|---|---|---|---|
| A - jet engine | 9 | 2 deep | 32,562 | 184 | 58.5 | 217 | 1,001 MB |
| B - car engine | 20 | 3 deep | 30,602 | 117 | 36.9 | 367 | 957 MB |
| C - exploded gearbox | 11 | 3 deep | 25,424 | 42 | 48.1 | 710 | 578 MB |
| D - cutaway pump | 14 | 3 deep | 40,170 | 85 | 32.8 | 800 | 962 MB |
| E - driven spring | 12 | 2 deep | 4,368 | 17 | 38.1 | 620 | 838 MB |

The frame rate and the focus measure move a little from run to run - the
first is the renderer, the second depends on what the picture happens to
hold - so they are one run's readings, not a specification. The memory is
the whole browser tree: seven processes.

Every case passed every check: the parts are there and named, the
hierarchy is a tree, the explosion reaches 85%, the section plane turns
on, the selection is reported, the isolation leaves exactly the right
family visible, the sliders move, and pausing holds every reading still.

**The mechanisms are checked against the mathematics, not against a
picture.** In case B the piston is at 1.6770 m at the crank angle the
scene reports, and the exact slider-crank solution puts it at 1.6797 m -
0.0027 m out, which is the rounding of the reported angle. In case E the
amplitude the run reached is 52.0 mm and the closed form
`F / sqrt((k - m w^2)^2 + (c w)^2)` says 52.0 mm. These are the
acceptance tests for "a simulation, not an animation".

**Against the first implementation, on the same subject.** The first
implementation's car engine is kept, untouched, in
`tests/fixtures/visualizations/v1-car-engine/`. It is what the model
actually produced before the kit existed: a box, a cylinder and a group
of cylinders, the rods attached to the crankshaft because the rods did
not reach the pistons, the pistons moving on a sine wave, and a
`metallic` property that three.js does not have, so the material was
silently wrong. Both were run on the same machine, in the same browser,
at the same size.

| | First implementation | This one |
|---|---|---|
| parts in the scene | 3 | 20 |
| depth of the tree | 1 | 3 |
| triangles | not reported | 30,602 |
| draw calls | not reported | 117 |
| focus measure | 21-44 across runs | 364 |
| size of the picture | 10,349 B | 67,986 B |
| memory, whole browser | 523 MB | 947 MB |
| complaints in the log | 3 | 0 |

The first implementation's focus measure is not stable, and that is the
point: on a picture that is almost entirely a flat grey box, what the
measure finds is the compression noise, not detail. This one's is stable
at 340-400 because there is detail to find. Either way the difference is
an order of magnitude, from the same subject, on the same machine.

The three complaints in the first implementation's log are all the same
one: its material used `metallic`, which is not a property of a
`MeshStandardMaterial`, so three.js quietly ignored it and the parts
were not metallic at all. The workbench does not have that problem,
because the kit owns the materials.

## 12. Who writes the scene

A visualization is not a sentence. It is a few hundred lines of Three.js
that has to run the first time, in a browser, on an integrated GPU. So the
model that writes it is the model the owner picked for **writing code** -
the service under ENGINE & PROVIDERS -> CODING, the same slot the coding
agent uses.

``
coding provider first, Gemini behind it, always
``

The ladder is one traversal: the chosen service is put in front and the
Gemini rungs stay behind it. A service that is down, has no key, or
answers with nothing usable still ends in an answer rather than in
silence, and nothing about the voice changes.

### NVIDIA NIM

NVIDIA's hosted models are in the catalogue under the name **NVIDIA NIM**,
pointing at

``
https://integrate.api.nvidia.com/v1
``

which speaks the same `/v1/chat/completions` protocol as every other service in
that list, so it needs no new code - only a key.

The catalogue is read LIVE from the endpoint, so the model dropdown shows
exactly what your key can reach. On this machine it offers 33 models,
among them:

- `nvidia/nemotron-3-ultra-550b-a55b` - NVIDIA's flagship, and the default
- `moonshotai/kimi-k3.1-pro` - reasoning, tools, and it can read the
  picture of the scene during the repair pass
- `thinkingmachines/inkling-2-small` and `thinkingmachines/inkling-2-mini` - code
  specialists
- `poolside/laguna-xs-2.1` - a code model
- `stepfun-ai/step-5-preview`, `z-ai/glm-5.3-flash`,
  `mistralai/mistral-large-4-1t-a52b`

To use it:

1. Open ENGINE & PROVIDERS (the gear).
2. In the CODING box, choose **NVIDIA NIM**.
3. Paste the key into **API key**.
4. Press **APPLY**.

The key is never typed into a chat, never read out of a message and never
written by a script. It lives in `config/api_keys.json` and is read through
`memory/config_manager.py`, like every other setting.

Check it at any time:

``
python tools/visualization_provider_check.py
python tools/visualization_provider_check.py --live
python tools/visualization_provider_check.py --models
``

### Reading what a code model sends back

A code model asked for one JSON object holding source code very often
writes that code with real line breaks inside the string values. That is
not JSON, and the answer used to be thrown away over an escaping detail
nobody could see.

So the reader is forgiving in three specific ways, and no others:

- a line break written inside a string is put back as an escape
- a comma before a closing bracket is dropped
- a file written as a list of lines is joined

If the answer still cannot be read, the second attempt is told so
explicitly - "YOUR LAST ANSWER COULD NOT BE READ" - instead of being
asked the same question again in the same words.

### Who wrote this scene

The project records the service and the model that wrote it, and the HUD
shows it on the telemetry panel, under the status line:

``
PWR Reactor - NVIDIA NIM - nvidia/nemotron-3-ultra-550b-a55b
``

A scene written by one model and a scene written by another are not the
same thing, and the panel must not imply otherwise.

## 13. Known limits

- **The frame has to travel.** The scene renders at 39-60 frames a
  second in the browser, and the HUD receives about 20-30 of them. The
  bottleneck is the journey, not the drawing: the picture is encoded as
  JPEG, carried over a socket and decoded by Qt. It feels direct, and it
  is not a native surface.
- **The high preset costs about a gigabyte.** The whole browser tree
  takes 578-1,001 MB with the supersampling and the 2K shadow maps on,
  against 523 MB for the first implementation. On this machine that fits,
  but it is the number to watch on a smaller one; the kit drops the
  preset by itself when the frame rate falls.
- **The model writes the code**, so the quality of a visualization is the
  quality of the model. The validator stops unsafe code; it cannot make
  bad code good. Which model that is is now the owner's choice - see
  section 12 - and the scene says on its face which one wrote it.
- **One live visualization at a time** in the central stage. The tile mode
  shows several surfaces, but only one of them can be a live browser.
- **The libraries are large.** Plotly basic is a megabyte; p5 is a
  megabyte. They are loaded only when the chosen engine needs them, and
  never from a network.
- **No sound** comes out of a visualization. Chromium starts muted.
- **Three.js needs WebGL.** It is available on this machine through
  Direct3D11, and the renderer reports which one it got; a machine
  without a usable GPU falls back to software, which is slower but works.
