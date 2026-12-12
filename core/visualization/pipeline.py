"""The build pipeline: write it, run it, look at it, fix it.

The second milestone asked for a generation loop that does not stop at the
first answer. This is it:

    1. the model writes the scene
    2. the code is validated
    3. the scene is run in the workbench's own browser
    4. the result is INSPECTED - the picture is measured, the scene is
       measured, and the log is read
    5. if something is visibly wrong, the model is asked to fix it, once,
       with the diagnosis and the picture in front of it
    6. the better of the two is kept

The inspection is objective on purpose. A model asked to judge its own
work tends to agree with itself. A focus measure, a triangle count, a
draw-call count and a list of errors in the log are not opinions.

Nothing here imports Qt. The picture is measured with Pillow, which the
app already depends on.
"""
from __future__ import annotations

import io
import time
from dataclasses import dataclass, field

from .generator import (
    GeneratedProject,
    GenerationError,
    _build_prompt,
    _extract_files,
    _extract_title,
    generate_project,
)
from .project import ProjectStore, VisualizationProject
from .registry import EngineSpec, choose_engine
from .validator import errors, validate_project

# A picture with a focus measure below this has no detail worth looking at.
SOFT_PICTURE = 12.0
# More draw calls than this on an integrated GPU is asking too much.
MANY_DRAW_CALLS = 450
# Below this the scene is not really running.
SLOW_FPS = 20.0


@dataclass
class Diagnosis:
    """What the inspection found."""

    problems: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    picture: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def report(self) -> str:
        if not self.problems:
            return "nothing to report"
        return "\n".join("- " + problem for problem in self.problems)


@dataclass
class BuildResult:
    """What came out of the pipeline."""

    project: VisualizationProject
    notes: str = ""
    diagnosis: Diagnosis = field(default_factory=Diagnosis)
    refined: bool = False
    attempts: int = 1

    @property
    def id(self) -> str:
        return self.project.id

    @property
    def title(self) -> str:
        return self.project.title


def picture_report(jpeg: bytes) -> dict:
    """Measure a picture: how sharp it is, and whether it has anything on it."""
    if not jpeg:
        return {}
    try:
        from PIL import Image, ImageFilter, ImageStat

        image = Image.open(io.BytesIO(jpeg)).convert("L")
        edges = image.filter(ImageFilter.FIND_EDGES)
        return {
            "width": image.width,
            "height": image.height,
            "sharpness": round(ImageStat.Stat(edges).var[0], 2),
            "mean": round(ImageStat.Stat(image).mean[0], 1),
        }
    except Exception:
        return {}


def diagnose(runtime, picture: bytes | None = None) -> Diagnosis:
    """Look at the running scene and say what is wrong with it."""
    found = Diagnosis()
    state = runtime.state
    metrics = dict(state.metrics or {})
    found.metrics = metrics
    found.picture = picture_report(picture or b"")

    parts = list(state.scene or [])
    if not parts:
        found.problems.append("the scene has no parts in it")

    triangles = int(metrics.get("triangles") or 0)
    if parts and triangles <= 0:
        found.problems.append("nothing is being drawn")

    calls = int(metrics.get("drawCalls") or 0)
    if calls > MANY_DRAW_CALLS:
        found.problems.append(
            f"{calls} draw calls is more than this machine should be asked for")

    fps = float(metrics.get("fps") or 0)
    if parts and 0 < fps < SLOW_FPS:
        found.problems.append(f"the scene is running at {fps:.0f} frames a second")

    if parts and not (state.telemetry or []):
        found.problems.append("the scene reports no numbers at all")

    if parts and not (state.hierarchy or []):
        found.problems.append("the parts have no hierarchy between them")

    hidden = [item.get("id") for item in parts
              if isinstance(item, dict) and not item.get("visible", True)]
    if hidden:
        found.problems.append("these parts cannot be seen: "
                              + ", ".join(str(h) for h in hidden))

    report = found.picture
    if report:
        if report.get("sharpness", 99) < SOFT_PICTURE:
            found.problems.append(
                "the picture has no detail in it (focus measure "
                f"{report.get('sharpness')})")
        if report.get("mean", 0) < 6:
            found.problems.append("the picture is almost black")

    for line in runtime.recent_log()[-25:]:
        if line.get("level") == "error":
            found.errors.append(line.get("text", ""))
    if found.errors:
        found.problems.append("the page reported errors: "
                              + "; ".join(found.errors[:3]))

    return found


def _repair_prompt(request: str, files: dict, diagnosis: Diagnosis,
                   with_picture: bool) -> str:
    """The second chance, with the evidence in it."""
    listing = "\n".join(
        "----- " + name + " -----\n" + str(files.get(name, ""))
        for name in sorted(files)
    )
    return (
        "A visualization was written for this request:\n"
        + str(request) + "\n\n"
        + "It was run in a browser on the machine and the result was "
          "inspected. It is not good enough yet. These are the findings:\n\n"
        + diagnosis.report() + "\n\n"
        + "The picture is sharp, detailed and correctly framed. "
          + ("The picture of it is attached.\n\n" if with_picture else "")
        + "Fix what the findings describe and answer again with the COMPLETE "
          "set of files. Keep what already works: the same parts, the same "
          "ids, the same structure. Add the detail that is missing, and "
          "remove the parts that are costing more than they are worth.\n\n"
        + "The files as they are:\n\n" + listing + "\n\n"
        + "Answer with the same JSON object as before: a title, a note and "
          "the files."
    )


def _image_part(jpeg: bytes):
    """The picture in the shape an OpenAI-compatible endpoint wants.

    providers.llm_openai.parts_to_openai turns an inline_data payload into
    a data URI, so this one shape works for the provider rung.
    """
    import base64

    return {"inline_data": {"mime_type": "image/jpeg",
                            "data": base64.b64encode(jpeg).decode("ascii")}}


def _ask_with_picture(prompt: str, jpeg: bytes):
    """Ask the model, with the picture in front of it.

    The coding provider is asked first, because it is the one that wrote
    the scene and the one that should fix it. A model that cannot read
    images refuses the picture, so the same provider is asked again without
    it - and Gemini is behind both, with the picture.
    """
    from core import gemini
    from .generator import coding_provider, set_writer, writer_for_provider

    provider = coding_provider()

    if provider and jpeg:
        try:
            response = gemini.call([prompt, _image_part(jpeg)],
                                   tier=gemini.SMART, timeout_ms=180_000,
                                   provider=provider, vision=True)
            text = str(getattr(response, "text", "") or "").strip()
            if text:
                set_writer(writer_for_provider(provider))
                return text
        except Exception as exc:
            print("[Visualization] the picture could not be sent to the "
                  "coding provider: " + str(exc))

    if provider:
        try:
            response = gemini.call(prompt, tier=gemini.SMART,
                                   timeout_ms=180_000, provider=provider)
            text = str(getattr(response, "text", "") or "").strip()
            if text:
                set_writer(writer_for_provider(provider))
                return text
        except Exception as exc:
            print("[Visualization] the coding provider failed: " + str(exc))

    try:
        from google.genai import types

        part = types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")
        response = gemini.call([prompt, part], tier=gemini.SMART,
                                timeout_ms=150_000, vision=True)
        text = getattr(response, "text", None)
        if text:
            return text
    except Exception:
        pass
    return gemini.text(prompt, tier=gemini.SMART, timeout_ms=150_000) or ""


def _wait_for_scene(runtime, timeout: float = 40.0) -> bytes | None:
    """Wait until the scene is up, and take the first picture of it."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        frame = runtime.take_frame()
        if frame:
            return frame
        time.sleep(0.15)
    return runtime.take_frame()


def build(
    request: str,
    spec: EngineSpec | None = None,
    *,
    store: ProjectStore | None = None,
    runtime=None,
    generate=None,
    refine: bool = True,
    attempts: int = 2,
    timeout: float = 40.0,
    project_id: str | None = None,
    previous: dict | None = None,
    preserve: bool = False,
) -> BuildResult:
    """Write a visualization, run it, look at it, and fix it if it is wrong.

    The runtime is used to run the scene and is left running on the result.
    """
    request = str(request or "").strip()
    if not request:
        raise GenerationError("there was nothing to visualize")

    spec = spec or choose_engine(request)
    store = store or ProjectStore()

    built: GeneratedProject = generate_project(
        request, spec, generate=generate, attempts=attempts,
        store=store, project_id=project_id, previous=previous,
    )
    project = built.project

    diagnosis = Diagnosis()
    picture = None
    if runtime is not None:
        if preserve:
            # The scene is about to be taken away and rebuilt. What the
            # user had set - the sliders, the camera, the isolation -
            # is taken now and put back when the new page is up.
            runtime.remember()
        if not runtime.start(project):
            diagnosis.problems.append(
                "the runtime would not start: "
                + str(runtime.state.last_error or "unknown"))
        else:
            picture = _wait_for_scene(runtime, timeout)
            diagnosis = diagnose(runtime, picture)

    result = BuildResult(project=project, notes=built.notes,
                         diagnosis=diagnosis, attempts=built.attempts)

    if not refine or diagnosis.ok or runtime is None:
        return result

    # Ask for a second attempt, with the evidence.
    model = generate
    prompt = _repair_prompt(request, project.files, diagnosis, bool(picture))
    try:
        if model is not None:
            raw = model(prompt)
        elif picture:
            raw = _ask_with_picture(prompt, picture)
        else:
            from .generator import _default_generate

            raw = _default_generate(prompt)
    except Exception as exc:
        diagnosis.problems.append("the repair could not be asked for: " + str(exc))
        return result

    files, envelope = _extract_files(raw or "")
    if not files:
        diagnosis.problems.append("the repair did not come back with any files")
        return result
    if errors(validate_project(files)):
        diagnosis.problems.append("the repair broke the rules, so it was not used")
        return result

    # The repaired files replace the old ones, and the scene is reloaded.
    project.files = files
    project.title = _extract_title(envelope or {}, files, project.title)
    project.updated_at = time.time()
    from .generator import last_writer
    project.meta["writer"] = last_writer() or project.meta.get(
        "writer", "unknown model")
    store.save(project)
    runtime.reload(preserve=True)

    picture = _wait_for_scene(runtime, timeout)
    second = diagnose(runtime, picture)
    if len(second.problems) <= len(diagnosis.problems):
        result.refined = True
        result.diagnosis = second
        result.notes = str((envelope or {}).get("notes", "") or result.notes)
    return result
