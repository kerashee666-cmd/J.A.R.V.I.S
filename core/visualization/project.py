"""The visualization project model and the store that keeps projects on disk.

A project is a small folder of text files - an HTML entry point and whatever
CSS and JavaScript the generated code wants beside it. It lives under the
app's own data directory, never in the source tree, and it is addressed by a
short id so the HUD can hold one project open while another is built.

The store is deliberately small and synchronous: projects are a few kilobytes
of text and are touched a handful of times a minute at most.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENTRY_FILE = "index.html"


class ProjectError(RuntimeError):
    """A project could not be created, read or written."""


def default_root() -> Path:
    """Where projects live: the app's own data directory."""
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        root = os.environ.get("XDG_DATA_HOME")
    if not root:
        root = str(Path.home() / ".local" / "share")
    return Path(root) / "Mark-LVIII" / "visualizations"


@dataclass
class VisualizationProject:
    """One visualization: its files, its engine, and what it is called."""

    id: str
    title: str
    engine: str
    files: dict[str, str] = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0
    request: str = ""
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _ID_RE.match(str(self.id or "")):
            raise ValueError("a project id is 1-48 lowercase letters, digits or dashes")
        if not str(self.title or "").strip():
            raise ValueError("a project needs a title")
        if not _SAFE_NAME.match(ENTRY_FILE):
            raise ValueError("the entry file name is not safe")

    @property
    def entry(self) -> str:
        return ENTRY_FILE

    def file(self, name: str) -> str:
        if not _SAFE_NAME.match(str(name or "")):
            raise ProjectError("that file name is not allowed")
        return self.files.get(name, "")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "engine": self.engine,
            "files": dict(self.files),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "request": self.request,
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "VisualizationProject":
        files = data.get("files")
        files = {str(k): str(v) for k, v in files.items()} if isinstance(files, dict) else {}
        return cls(
            id=str(data.get("id") or ""),
            title=str(data.get("title") or ""),
            engine=str(data.get("engine") or ""),
            files=files,
            created_at=float(data.get("created_at") or 0.0),
            updated_at=float(data.get("updated_at") or 0.0),
            request=str(data.get("request") or ""),
            meta=data.get("meta") if isinstance(data.get("meta"), dict) else {},
        )


class ProjectStore:
    """Projects on disk, one folder each."""

    def __init__(self, root: Path | str | None = None):
        self.root = Path(root) if root is not None else default_root()
        self.root.mkdir(parents=True, exist_ok=True)

    def folder(self, project_id: str) -> Path:
        if not _ID_RE.match(str(project_id or "")):
            raise ProjectError("that project id is not allowed")
        return self.root / project_id

    def save(self, project: VisualizationProject) -> VisualizationProject:
        """Write the project out, replacing anything already there."""
        folder = self.folder(project.id)
        try:
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True, exist_ok=True)
            for name, content in project.files.items():
                if not _SAFE_NAME.match(str(name or "")):
                    raise ProjectError("that file name is not allowed")
                (folder / name).write_text(str(content), encoding="utf-8")
            meta = {
                "id": project.id,
                "title": project.title,
                "engine": project.engine,
                "request": project.request,
                "created_at": project.created_at,
                "updated_at": project.updated_at,
                "meta": project.meta,
            }
            (folder / "project.json").write_text(
                json.dumps(meta, indent=2, default=str), encoding="utf-8"
            )
        except OSError as exc:
            raise ProjectError(f"could not write the project: {exc}") from exc
        return project

    def load(self, project_id: str) -> VisualizationProject:
        folder = self.folder(project_id)
        meta_file = folder / "project.json"
        if not meta_file.is_file():
            raise ProjectError("that project does not exist")
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ProjectError(f"the project metadata is unreadable: {exc}") from exc
        files: dict[str, str] = {}
        for path in folder.iterdir():
            if path.is_file() and path.name != "project.json" and _SAFE_NAME.match(path.name):
                try:
                    files[path.name] = path.read_text(encoding="utf-8")
                except OSError:
                    continue
        return VisualizationProject.from_dict({**meta, "files": files})

    def list(self) -> list[VisualizationProject]:
        """Every project on disk, newest first."""
        projects: list[VisualizationProject] = []
        if not self.root.is_dir():
            return projects
        for folder in self.root.iterdir():
            if not folder.is_dir() or not _ID_RE.match(folder.name):
                continue
            try:
                projects.append(self.load(folder.name))
            except ProjectError:
                continue
        projects.sort(key=lambda item: item.updated_at, reverse=True)
        return projects

    def delete(self, project_id: str) -> bool:
        folder = self.folder(project_id)
        if not folder.is_dir():
            return False
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            raise ProjectError(f"could not remove the project: {exc}") from exc
        return True

    @staticmethod
    def new_id(title: str) -> str:
        """A short, readable, collision-resistant id."""
        slug = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
        slug = slug[:32].strip("-") or "scene"
        return f"{slug}-{uuid.uuid4().hex[:6]}"
