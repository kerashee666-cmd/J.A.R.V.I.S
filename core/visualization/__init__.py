"""The Visualization Workbench: JARVIS writes code, a sandbox runs it.

What lives here
---------------
    bridge      the wire protocol - commands down, frames and state up
    project     the project model and the store that keeps projects on disk
    registry    the engines the workbench can serve and how to load them
    validator   the static checks generated code must pass before it runs
    generator   JARVIS as the visualization programmer - it writes the code
    runtime     the host side of the isolated runtime
    worker      the Chromium process that actually runs a visualization
    pipeline    write it, run it, look at it, fix it, keep the better one

None of this imports Qt. The package is deliberately free of any GUI
dependency so it can be tested, run headless and driven from a tool
without a window ever existing. The Qt surface lives in
gui/visualization_panel.py and is reached only through signals.
"""
from __future__ import annotations

from .bridge import (
    COMMAND_VOCABULARY,
    STATE_SCHEMA,
    Command,
    CommandError,
    RuntimeError_,
    decode_message,
    encode_frame,
    encode_message,
    read_frame,
)
from .generator import (
    GeneratedProject,
    GenerationError,
    generate_project,
)
from .pipeline import (
    BuildResult,
    Diagnosis,
    build,
    diagnose,
    picture_report,
)
from .project import (
    ENTRY_FILE,
    ProjectError,
    ProjectStore,
    VisualizationProject,
)
from .registry import (
    ENGINE_REGISTRY,
    EngineSpec,
    choose_engine,
    engine_report,
)
from .runtime import (
    RuntimeState,
    VisualizationRuntime,
    active_runtime,
    set_active_runtime,
)
from .validator import (
    ValidationProblem,
    errors,
    validate_project,
)

__all__ = [
    "COMMAND_VOCABULARY",
    "ENTRY_FILE",
    "STATE_SCHEMA",
    "BuildResult",
    "Command",
    "Diagnosis",
    "CommandError",
    "ENGINE_REGISTRY",
    "EngineSpec",
    "GeneratedProject",
    "GenerationError",
    "ProjectError",
    "ProjectStore",
    "RuntimeError_",
    "RuntimeState",
    "ValidationProblem",
    "VisualizationProject",
    "VisualizationRuntime",
    "active_runtime",
    "build",
    "choose_engine",
    "diagnose",
    "decode_message",
    "encode_frame",
    "encode_message",
    "engine_report",
    "errors",
    "generate_project",
    "picture_report",
    "read_frame",
    "set_active_runtime",
    "validate_project",
]
