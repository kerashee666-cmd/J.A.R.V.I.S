"""Static checks run on generated code before anything is executed.

Generated code is written by a model, on the user's machine, and then run.
Before it runs, it is read. Nothing here executes anything: these are text
checks over the files of a project, and they are the reason a visualization
cannot reach the filesystem, the shell or the network.

Two levels of finding:
    error    the project will not run. These stop it.
    warning  it will run, but it is worth saying out loud.

The rules are deliberately blunt. A visualization is a picture and a set of
controls; there is no honest reason for it to open a socket.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ValidationProblem:
    """One thing that is wrong with a generated project."""

    severity: str      # "error" | "warning"
    file: str
    message: str
    line: int = 0

    def __str__(self) -> str:
        where = f"{self.file}:{self.line}" if self.line else self.file
        return f"[{self.severity}] {where} {self.message}"


# Patterns that must never appear in generated code.
_FORBIDDEN: tuple[tuple[str, str], ...] = (
    (r'\beval\s*\(', 'eval() runs code the workbench never checked'),
    (r'\bnew\s+Function\s*\(', 'new Function() builds code the workbench never checked'),
    (r'\bdocument\.cookie\b', 'the page has no business reading cookies'),
    (r'\bwindow\.open\s*\(', 'a visualization may not open windows'),
    (r'\bnavigator\.clipboard\b', 'the clipboard is not there for the visualization to read'),
    (r'\bnavigator\.geolocation\b', 'the location is not there for the visualization to read'),
    (r'\bnavigator\.mediaDevices\b', 'the visualization may not open other cameras'),
    (r'\bprocess\.(env|argv)\b', 'the host process is not reachable from here'),
    (r'\brequire\s*\(', 'there is no module system in the sandbox'),
    (r'\bimportScripts\s*\(', 'no other scripts may be pulled in'),
    (r'\bXMLHttpRequest\b', 'the visualization may not make requests'),
    (r'\bnew\s+WebSocket\b', 'the visualization may not open a socket'),
    (r'\bEventSource\b', 'the visualization may not open a stream'),
    (r'\bindexedDB\b', 'the visualization may not use a database'),
    (r'<\s*iframe\b', 'an iframe could load anything at all'),
    (r'\bpostMessage\s*\(', 'the page may only talk to the workbench bridge'),
)

# Network references. A relative path is fine - that is the workbench's own
# server. Anything with a scheme, or a protocol-relative //host, is not.
_EXTERNAL_URL = re.compile(
    r'(?i)\b(?:https?|ftp|ws|wss|file)\s*:'
    r'|(?<![:\w])//[a-z0-9][a-z0-9.-]*\.[a-z]{2,}'
)

# A script, stylesheet or picture pulled in from somewhere.
_EXTERNAL_TAG = re.compile(
    r'''(?is)<\s*(script|link|img|source|video|audio|iframe|embed|object)
        [^>]*?\b(?:src|href|data)\s*=\s*["']([^"']+)["']'''
)

_SAFE_FILE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def validate_project(files: dict, *, require_bridge: bool = True) -> list:
    """Read a project's files and report everything that is wrong with them."""
    problems: list = []
    if not isinstance(files, dict) or not files:
        return [ValidationProblem("error", "project", "the project has no files")]

    for name in files:
        if not _SAFE_FILE.match(str(name or "")):
            problems.append(ValidationProblem(
                "error", str(name), "that file name is not allowed"
            ))

    if "index.html" not in files:
        problems.append(ValidationProblem(
            "error", "project", "the project needs an index.html"
        ))

    for name, content in files.items():
        if not isinstance(content, str):
            problems.append(ValidationProblem(
                "error", str(name), "a project file must be text"
            ))
            continue
        text = content

        for pattern, message in _FORBIDDEN:
            for match in re.finditer(pattern, text):
                problems.append(ValidationProblem(
                    "error", str(name), message, _line_of(text, match.start())
                ))

        for match in _EXTERNAL_URL.finditer(text):
            snippet = match.group(0).strip()
            if snippet.lower().startswith("data:"):
                continue
            problems.append(ValidationProblem(
                "error", str(name),
                f"the visualization may not reach outside ({snippet})",
                _line_of(text, match.start()),
            ))

        for match in _EXTERNAL_TAG.finditer(text):
            target = (match.group(2) or "").strip()
            if not target or target.startswith(("#", "data:")):
                continue
            if _EXTERNAL_URL.search(target):
                problems.append(ValidationProblem(
                    "error", str(name),
                    f"the page may not load {target} from outside",
                    _line_of(text, match.start()),
                ))

    if require_bridge:
        html = files.get("index.html", "")
        if html and "jarvis" not in html.lower():
            problems.append(ValidationProblem(
                "error", "index.html",
                "the page does not use the workbench bridge, so it cannot be driven",
            ))
        if html and "<canvas" not in html.lower() and "id=" not in html.lower():
            problems.append(ValidationProblem(
                "warning", "index.html",
                "the page has neither a canvas nor an element to draw into",
            ))

    return problems


def errors(problems: list) -> list:
    """Only the findings that stop a project from running."""
    return [problem for problem in problems if problem.severity == "error"]
