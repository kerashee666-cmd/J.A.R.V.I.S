"""Bridge JARVIS JSON memory to Obsidian's human-readable knowledge layer."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from memory.memory_manager import load_memory, update_memory, search_memory
from .knowledge import ObsidianKnowledgeService


KIDE_PROVENANCE = (
    "Observed",
    "User_Reported",
    "Derived",
    "Predicted",
    "Hypothetical",
    "Disputed",
    "Unknown",
)

_CATEGORY_TYPES = {
    "identity": "Semantic",
    "preferences": "Semantic",
    "projects": "Semantic",
    "relationships": "Semantic",
    "wishes": "Semantic",
    "notes": "Semantic",
    "sessions": "Episodic",
    "procedures": "Procedural",
}


class ObsidianMemoryBridge:
    def __init__(self, knowledge: ObsidianKnowledgeService) -> None:
        self.knowledge = knowledge

    @staticmethod
    def normalize_provenance(value: str = "") -> str:
        value = str(value or "Unknown").strip().replace("-", "_").replace(" ", "_")
        aliases = {item.lower().replace("_", ""): item for item in KIDE_PROVENANCE}
        return aliases.get(value.lower().replace("_", ""), "Unknown")

    def remember(
        self,
        *,
        title: str,
        content: str,
        category: str = "notes",
        key: str = "",
        provenance: str = "User_Reported",
        confidence: float = 0.8,
        source: str = "",
        folder: str = "JARVIS-KNOWLEDGE/01-MEMORY/Semantic",
        tags: list[str] | None = None,
        confirm_overwrite: bool = False,
    ) -> dict:
        provenance = self.normalize_provenance(provenance)
        confidence = max(0.0, min(1.0, float(confidence)))
        memory_type = _CATEGORY_TYPES.get(category, "Semantic")
        slug = self._slug(title)
        path = f"{folder}/{slug}"
        duplicates = self.knowledge.duplicate_candidates(title, content)
        if duplicates:
            existing = duplicates[0]["path"]
            if not confirm_overwrite:
                return {
                    "status": "duplicate",
                    "requires_confirmation": True,
                    "existing_path": existing,
                    "reason": duplicates[0]["reason"],
                }
            update = (
                "\n\n## JARVIS Update "
                + datetime.now().strftime("%Y-%m-%d %H:%M")
                + "\n\n"
                + content.strip()
                + "\n\n"
                + f"_Provenance: {provenance}; Confidence: {confidence:.2f}"
                + (f"; Source: {source}" if source else "")
                + "_\n"
            )
            note = self.knowledge.update_note(existing, update, preserve=True)
        else:
            note = self.knowledge.create_note(
                path,
                self.render_note(
                    title=title,
                    content=content,
                    provenance=provenance,
                    confidence=confidence,
                    source=source,
                    memory_type=memory_type,
                    tags=tags,
                ),
                folder="",
                confirm_overwrite=confirm_overwrite,
            )
            existing = note["path"]

        metadata = {
            "value": content,
            "provenance": provenance,
            "confidence": confidence,
            "memory_type": memory_type,
            "obsidian_note": existing,
        }
        if source:
            metadata["source"] = source
            metadata["sources"] = [source]
        key = key or slug.replace("-", "_")
        update_memory({category: {key: metadata}})
        return {
            "status": "remembered",
            "path": existing,
            "provenance": provenance,
            "confidence": confidence,
            "memory_type": memory_type,
        }

    def retrieve_context(self, query: str, limit: int = 12) -> dict:
        knowledge = self.knowledge.search(query, limit=limit)
        memories = search_memory(query, limit=limit)
        return {
            "query": query,
            "knowledge": knowledge,
            "memory": memories,
        }

    def related(self, path: str, limit: int = 20) -> list[dict]:
        return self.knowledge.find_related(path, limit=limit)

    def project_history(self, project: str, limit: int = 20) -> list[dict]:
        rows = self.knowledge.search(project, limit=limit)
        project_rows = []
        for row in rows:
            path = row["path"].lower()
            if "project" in path or project.lower() in path:
                project_rows.append(row)
        if not project_rows:
            project_rows = rows
        return project_rows[:limit]

    @staticmethod
    def should_auto_note(text: str, *, enabled: bool = False) -> bool:
        """Conservative policy for automatic note-taking.

        Gating is off unless explicitly enabled. Even then, only durable
        instructions, decisions, discoveries, milestones, bugs and findings
        qualify; greetings and temporary exchanges do not.
        """
        if not enabled:
            return False
        words = set(re.findall(r"[a-z0-9]+", str(text or "").lower()))
        durable = {
            "architect", "architecture", "decision", "decided",
            "discovery", "discovered", "milestone", "bug", "fixed",
            "resolved", "resolved", "instruction", "remember", "project",
            "design", "finding", "research", "requirement", "important",
        }
        return bool(words.intersection(durable))

    def inspect_relationships(self, path: str = "") -> dict:
        return self.knowledge.inspect_relationships(path)

    def verify_memory(self) -> dict:
        memory = load_memory()
        missing_note = []
        unverified = []
        for category, items in memory.items():
            if not isinstance(items, dict):
                continue
            for key, entry in items.items():
                if not isinstance(entry, dict):
                    continue
                provenance = self.normalize_provenance(entry.get("provenance"))
                if provenance in ("Predicted", "Hypothetical", "Disputed", "Unknown"):
                    unverified.append(f"{category}/{key}:{provenance}")
                note = str(entry.get("obsidian_note") or "")
                if note and not self._note_exists(note):
                    missing_note.append(f"{category}/{key}:{note}")
        return {
            "unverified": unverified,
            "missing_obsidian_notes": missing_note,
        }

    def _note_exists(self, path: str) -> bool:
        try:
            self.knowledge.read_note(path)
            return True
        except Exception:
            return False

    @staticmethod
    def _slug(title: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9]+", "-", str(title).strip()).strip("-")
        return slug or "Untitled"

    @staticmethod
    def render_note(
        *,
        title: str,
        content: str,
        provenance: str,
        confidence: float,
        source: str,
        memory_type: str,
        tags: list[str] | None,
    ) -> str:
        tags = sorted(set(str(tag).strip().lstrip("#") for tag in (tags or []) if str(tag).strip()))
        frontmatter = [
            "---",
            f"title: \"{str(title).replace(chr(34), chr(39))}\"",
            f"created: {datetime.now().strftime('%Y-%m-%d')}",
            f"updated: {datetime.now().strftime('%Y-%m-%d')}",
            f"memory_type: {memory_type}",
            f"provenance: {provenance}",
            f"confidence: {confidence:.2f}",
        ]
        if source:
            frontmatter.append(f"source: \"{source.replace(chr(34), chr(39))}\"")
        if tags:
            frontmatter.append("tags:")
            frontmatter.extend(f"  - {tag}" for tag in tags)
        frontmatter.append("---")
        return "\n".join(frontmatter) + "\n\n# " + title + "\n\n" + content.strip() + "\n"
