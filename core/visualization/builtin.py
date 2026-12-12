"""Prepared visualizations that should not depend on a model-generated build."""
from __future__ import annotations

import time
from pathlib import Path

from .project import ProjectError, ProjectStore, VisualizationProject
from .validator import errors, validate_project


INLINE_FOUR_ID = "inline-four-engine"
_INLINE_FOUR_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "tests" / "fixtures" / "visualizations" / "car-engine"
)


def inline_four_project(store: ProjectStore) -> VisualizationProject:
    """Return the saved inline-four demo, installing its bundled source once."""
    try:
        return store.load(INLINE_FOUR_ID)
    except ProjectError:
        pass

    if not _INLINE_FOUR_SOURCE.is_dir():
        raise ProjectError("the prepared inline-four engine demo is missing")

    files = {
        path.name: path.read_text(encoding="utf-8")
        for path in _INLINE_FOUR_SOURCE.iterdir()
        if path.is_file() and path.suffix.lower() in (".html", ".js", ".css")
    }
    problems = errors(validate_project(files))
    if problems:
        raise ProjectError(
            "the prepared engine demo did not pass validation: "
            + "; ".join(str(problem) for problem in problems)
        )

    now = time.time()
    project = VisualizationProject(
        id=INLINE_FOUR_ID,
        title="Inline-four combustion engine",
        engine="three",
        files=files,
        created_at=now,
        updated_at=now,
        request="a detailed, running four-cylinder four-stroke car engine",
        meta={"writer": "bundled JARVIS demonstration"},
    )
    return store.save(project)
