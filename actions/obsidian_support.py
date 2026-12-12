"""Shared implementation for Obsidian action modules."""
from __future__ import annotations

from core.obsidian.service import get_obsidian_service
from core.obsidian.client import ObsidianError
from memory.config_manager import get_obsidian_config


def require_enabled():
    cfg = get_obsidian_config()
    if not cfg.get("enabled"):
        return None, None, "Obsidian integration is disabled in JARVIS settings."
    try:
        knowledge, bridge = get_obsidian_service()
        return knowledge, bridge, ""
    except Exception as exc:
        return None, None, f"Obsidian integration could not start: {exc}"


def search_knowledge(parameters=None, **_):
    knowledge, _, error = require_enabled()
    if error:
        return error
    query = str((parameters or {}).get("query") or "")
    limit = max(1, min(int((parameters or {}).get("limit") or 20), 100))
    if not query:
        return "A search query is required."
    try:
        rows = knowledge.search(query, limit=limit)
        if not rows:
            return f"No Obsidian knowledge matched '{query}'."
        return "\n".join(
            f"{row['path']} | score {row['score']} | {str(row.get('match') or '')[:240]}"
            for row in rows
        )
    except ObsidianError as exc:
        return f"Obsidian is unavailable: {exc}"


def read_knowledge(parameters=None, **_):
    knowledge, _, error = require_enabled()
    if error:
        return error
    path = str((parameters or {}).get("path") or "")
    if not path:
        return "A note path is required."
    try:
        content = knowledge.read_note(path)
        return content[:12000]
    except ObsidianError as exc:
        return f"Obsidian is unavailable: {exc}"


def create_knowledge_note(parameters=None, **_):
    knowledge, bridge, error = require_enabled()
    if error:
        return error
    title = str((parameters or {}).get("title") or "").strip()
    content = str((parameters or {}).get("content") or "").strip()
    if not title or not content:
        return "Both title and content are required."
    folder = str((parameters or {}).get("folder") or "")
    provenance = str((parameters or {}).get("provenance") or "User_Reported")
    tags = (parameters or {}).get("tags")
    tags = tags if isinstance(tags, list) else []
    result = bridge.remember(
        title=title,
        content=content,
        provenance=provenance,
        source=str((parameters or {}).get("source") or ""),
        confidence=float((parameters or {}).get("confidence") or 0.8),
        folder=folder or "JARVIS-KNOWLEDGE/01-MEMORY/Semantic",
        tags=tags,
        confirm_overwrite=bool((parameters or {}).get("confirm_overwrite", False)),
    )
    if result["status"] == "duplicate":
        return (
            "A related note already exists at "
            f"{result['existing_path']}. Set confirm_overwrite=true to update it."
        )
    return f"Created or updated knowledge note: {result['path']}"


def update_knowledge_note(parameters=None, **_):
    knowledge, _, error = require_enabled()
    if error:
        return error
    path = str((parameters or {}).get("path") or "")
    content = str((parameters or {}).get("content") or "")
    if not path or not content:
        return "Both path and content are required."
    if not bool((parameters or {}).get("confirm_overwrite", False)):
        return "Set confirm_overwrite=true before replacing an existing note."
    try:
        result = knowledge.update_note(
            path,
            content,
            preserve=bool((parameters or {}).get("preserve", True)),
        )
        return f"Updated knowledge note: {result['path']}"
    except ObsidianError as exc:
        return f"Obsidian is unavailable: {exc}"


def find_related_knowledge(parameters=None, **_):
    knowledge, _, error = require_enabled()
    if error:
        return error
    path = str((parameters or {}).get("path") or "")
    if not path:
        return "A note path is required."
    try:
        rows = knowledge.find_related(path, limit=int((parameters or {}).get("limit") or 20))
        return "\n".join(f"{row['relation']}: {row['path']}" for row in rows) or "No related notes found."
    except ObsidianError as exc:
        return f"Obsidian is unavailable: {exc}"


def retrieve_project_history(parameters=None, **_):
    _, bridge, error = require_enabled()
    if error:
        return error
    project = str((parameters or {}).get("project") or "")
    if not project:
        return "A project name is required."
    rows = bridge.project_history(project, limit=int((parameters or {}).get("limit") or 20))
    return "\n".join(f"{row['path']} | {str(row.get('match') or '')[:300]}" for row in rows) \
        or f"No project history found for '{project}'."


def retrieve_memory_context(parameters=None, **_):
    _, bridge, error = require_enabled()
    if error:
        return error
    query = str((parameters or {}).get("query") or "")
    if not query:
        return "A retrieval query is required."
    context = bridge.retrieve_context(query, limit=int((parameters or {}).get("limit") or 12))
    knowledge_lines = [
        f"{row['path']} | {str(row.get('match') or '')[:300]}"
        for row in context["knowledge"]
    ]
    sections = []
    if knowledge_lines:
        sections.append("Obsidian knowledge:\n" + "\n".join(knowledge_lines))
    if context["memory"] and "Nothing stored" not in context["memory"]:
        sections.append("JARVIS memory:\n" + context["memory"])
    return "\n\n".join(sections) or f"No grounded context found for '{query}'."


def inspect_knowledge_relationships(parameters=None, **_):
    _, bridge, error = require_enabled()
    if error:
        return error
    path = str((parameters or {}).get("path") or "")
    result = bridge.inspect_relationships(path)
    if path:
        outgoing = ", ".join(result["outgoing"]) or "none"
        backlinks = ", ".join(result["backlinks"]) or "none"
        tags = ", ".join(result["tags"]) or "none"
        return f"Note: {path}\nTags: {tags}\nOutgoing: {outgoing}\nBacklinks: {backlinks}"
    return f"Knowledge graph: {len(result['nodes'])} notes, {len(result['edges'])} wikilink edges"
