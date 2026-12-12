"""Knowledge indexing and retrieval for an Obsidian vault."""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import unquote

from .client import ObsidianClient, ObsidianError


_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_-]+)")


class ObsidianKnowledgeService:
    def __init__(
        self,
        client: ObsidianClient,
        vault_path: str | Path = "",
        index_path: str | Path = "",
    ) -> None:
        self.client = client
        self.vault_path = Path(vault_path).expanduser() if vault_path else None
        self.index_path = (
            Path(index_path)
            if index_path
            else Path(__file__).resolve().parents[2] / "memory" / "obsidian_index.sqlite3"
        )
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(
            str(self.index_path), check_same_thread=False, timeout=5.0
        )
        self._db.row_factory = sqlite3.Row
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS obsidian_notes (
                path TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                tags TEXT NOT NULL,
                outgoing TEXT NOT NULL,
                mtime REAL NOT NULL,
                size INTEGER NOT NULL,
                indexed_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS obsidian_notes_title
                ON obsidian_notes(title);
            CREATE TABLE IF NOT EXISTS obsidian_index_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _local_note_path(self, path: str) -> Path | None:
        if self.vault_path is None:
            return None
        raw = str(path or "").replace("\\", "/").lstrip("/")
        if ".." in raw.split("/"):
            return None
        if not raw.lower().endswith(".md"):
            raw += ".md"
        candidate = (self.vault_path / raw).resolve()
        try:
            candidate.relative_to(self.vault_path.resolve())
        except ValueError:
            return None
        return candidate

    def read_note(self, path: str) -> str:
        local = self._local_note_path(path)
        if local is not None and local.is_file():
            return local.read_text(encoding="utf-8")
        return self.client.read_note(path)

    def create_note(
        self,
        path: str,
        content: str,
        *,
        folder: str = "",
        confirm_overwrite: bool = False,
    ) -> dict:
        safe = self._normalize_path(path, folder)
        local = self._local_note_path(safe)
        if local is not None and local.exists() and not confirm_overwrite:
            raise ObsidianError("Note already exists; confirm overwrite before updating")
        try:
            result = self.client.create_note(safe, content)
            offline = False
        except ObsidianError as exc:
            if local is None:
                raise
            result = {"offline": True, "error": "Obsidian REST unavailable"}
            offline = True
        if local is not None:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(str(content or ""), encoding="utf-8")
        self.index_note(safe, content)
        return {"path": safe, "created": True, "offline": offline, "result": result}

    def update_note(
        self,
        path: str,
        content: str,
        *,
        preserve: bool = True,
    ) -> dict:
        safe = self._normalize_path(path)
        if preserve:
            existing = self.read_note(safe)
            if existing != content:
                content = existing.rstrip() + "\n\n" + str(content or "").strip() + "\n"
        try:
            result = self.client.update_note(safe, content)
            offline = False
        except ObsidianError as exc:
            if self._local_note_path(safe) is None:
                raise
            result = {"offline": True, "error": "Obsidian REST unavailable"}
            offline = True
        local = self._local_note_path(safe)
        if local is not None:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(content, encoding="utf-8")
        self.index_note(safe, content)
        return {"path": safe, "updated": True, "offline": offline, "result": result}

    def append_note(self, path: str, content: str) -> dict:
        safe = self._normalize_path(path)
        result = self.client.append_note(safe, content)
        existing = self.read_note(safe)
        combined = existing.rstrip() + "\n\n" + str(content or "").strip() + "\n"
        local = self._local_note_path(safe)
        if local is not None:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(combined, encoding="utf-8")
        self.index_note(safe, combined)
        return {"path": safe, "appended": True, "result": result}

    def search(self, query: str, limit: int = 20) -> list[dict]:
        query = str(query or "").strip()
        if not query:
            return []
        words = [word for word in re.findall(r"[A-Za-z0-9_-]+", query.lower()) if len(word) > 1]
        if not words:
            return []

        try:
            remote = self.client.search(query, limit=limit)
        except ObsidianError:
            remote = []

        remote_rows = []
        for item in remote:
            if not isinstance(item, dict):
                continue
            path = str(item.get("filename") or item.get("path") or "")
            if not path:
                continue
            remote_rows.append({
                "path": path,
                "title": Path(path).stem,
                "score": 10,
                "match": str(item.get("matches") or item.get("content") or "")[:500],
            })

        local_rows = self._search_index(words, limit)
        merged = {}
        for row in remote_rows + local_rows:
            path = row["path"]
            if path not in merged or row["score"] > merged[path]["score"]:
                merged[path] = row
        rows = sorted(merged.values(), key=lambda row: (-row["score"], row["path"]))
        return rows[:max(1, min(int(limit), 100))]

    def find_related(self, path: str, limit: int = 20) -> list[dict]:
        safe = self._normalize_path(path)
        content = self.read_note(safe)
        outgoing = self.outgoing_links(content)
        backlinks = self.backlinks(safe)
        rows = []
        seen = set()
        for link in outgoing + backlinks:
            target = self._normalize_path(link)
            if target in seen:
                continue
            seen.add(target)
            rows.append({
                "path": target,
                "relation": "outgoing" if link in outgoing else "backlink",
            })
        return rows[:max(1, min(int(limit), 100))]

    def inspect_relationships(self, path: str = "") -> dict:
        if path:
            safe = self._normalize_path(path)
            content = self.read_note(safe)
            return {
                "path": safe,
                "tags": self.tags(content),
                "outgoing": self.outgoing_links(content),
                "backlinks": self.backlinks(safe),
            }
        with self._lock:
            rows = self._db.execute(
                "SELECT path, outgoing FROM obsidian_notes ORDER BY path"
            ).fetchall()
        edges = []
        for row in rows:
            source = row["path"]
            for target in str(row["outgoing"] or "").split("\n"):
                if target:
                    edges.append({"source": source, "target": target, "type": "wikilink"})
        return {"nodes": [row["path"] for row in rows], "edges": edges}

    def tags(self, content: str) -> list[str]:
        found = set()
        frontmatter = re.match(r"(?s)^---\n(.*?)\n---", content or "")
        if frontmatter:
            block = frontmatter.group(1)
            lines = block.splitlines()
            in_tags = False
            for line in lines:
                stripped = line.strip()
                if re.match(r"^tags\s*:", stripped, re.I):
                    value = stripped.split(":", 1)[1].strip()
                    in_tags = True
                    if value:
                        found.update(
                            tag.strip().strip("[]\"'")
                            for tag in re.split(r"[,\s]+", value)
                            if tag.strip()
                        )
                    continue
                if in_tags and stripped.startswith("-"):
                    tag = stripped[1:].strip().strip("[]\"'")
                    if tag:
                        found.add(tag)
                    continue
                if in_tags and stripped and not stripped.startswith("#"):
                    in_tags = False
        found.update(match.lower() for match in _TAG_RE.findall(content or ""))
        return sorted(found)

    def outgoing_links(self, content: str) -> list[str]:
        found = []
        for match in _WIKILINK_RE.findall(content or ""):
            target = unquote(match).strip()
            if target and target not in found:
                found.append(target)
        return found

    def backlinks(self, path: str) -> list[str]:
        name = Path(path).stem.lower()
        found = []
        with self._lock:
            rows = self._db.execute(
                "SELECT path, content FROM obsidian_notes"
            ).fetchall()
        for row in rows:
            if row["path"] == path:
                continue
            for target in self.outgoing_links(row["content"]):
                if target.lower() in (name, str(row["path"]).lower()):
                    found.append(row["path"])
                    break
        return found

    def index_note(self, path: str, content: str) -> None:
        safe = self._normalize_path(path)
        title = Path(safe).stem
        tags = "\n".join(self.tags(content))
        outgoing = "\n".join(self.outgoing_links(content))
        local = self._local_note_path(safe)
        mtime = local.stat().st_mtime if local is not None and local.exists() else time.time()
        size = len(content.encode("utf-8"))
        with self._lock:
            self._db.execute(
                """
                INSERT INTO obsidian_notes
                    (path, title, content, tags, outgoing, mtime, size, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    title=excluded.title,
                    content=excluded.content,
                    tags=excluded.tags,
                    outgoing=excluded.outgoing,
                    mtime=excluded.mtime,
                    size=excluded.size,
                    indexed_at=excluded.indexed_at
                """,
                (safe, title, content, tags, outgoing, mtime, size, time.time()),
            )
            self._db.commit()

    def incremental_index(self, limit: int = 500) -> int:
        count = 0
        if self.vault_path is not None and self.vault_path.is_dir():
            for local in sorted(self.vault_path.rglob("*.md"))[:limit]:
                try:
                    stat = local.stat()
                    relative = local.relative_to(self.vault_path).as_posix()
                    with self._lock:
                        row = self._db.execute(
                            "SELECT mtime, size FROM obsidian_notes WHERE path=?",
                            (relative,),
                        ).fetchone()
                    if row is not None and abs(row["mtime"] - stat.st_mtime) < 0.001 \
                            and row["size"] == stat.st_size:
                        continue
                    content = local.read_text(encoding="utf-8")
                    self.index_note(relative, content)
                    count += 1
                except (OSError, UnicodeDecodeError):
                    continue
        return count

    def duplicate_candidates(self, title: str, content: str = "") -> list[dict]:
        title_fold = re.sub(r"[^a-z0-9]+", " ", str(title).lower()).strip()
        candidates = []
        if not title_fold:
            return candidates
        with self._lock:
            rows = self._db.execute(
                "SELECT path, title, content FROM obsidian_notes"
            ).fetchall()
        for row in rows:
            row_fold = re.sub(r"[^a-z0-9]+", " ", row["title"].lower()).strip()
            if title_fold == row_fold:
                candidates.append({"path": row["path"], "reason": "same title"})
                continue
            if content:
                overlap = self._simple_overlap(content, row["content"])
                if overlap >= 0.8:
                    candidates.append({"path": row["path"], "reason": "high content overlap"})
        return candidates

    def _search_index(self, words: list[str], limit: int) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT path, title, content, tags FROM obsidian_notes"
            ).fetchall()
        out = []
        for row in rows:
            hay = (" ".join((row["title"], row["tags"], row["content"]))).lower()
            score = sum(8 if word == row["title"].lower() else 3
                         for word in words if word in hay)
            if score:
                out.append({
                    "path": row["path"],
                    "title": row["title"],
                    "score": score,
                    "match": row["content"][:500],
                })
        return sorted(out, key=lambda row: (-row["score"], row["path"]))[:limit]

    @staticmethod
    def _simple_overlap(left: str, right: str) -> float:
        left_words = set(re.findall(r"[a-z0-9]+", left.lower()))
        right_words = set(re.findall(r"[a-z0-9]+", right.lower()))
        if not left_words or not right_words:
            return 0.0
        return len(left_words & right_words) / max(len(left_words), len(right_words))

    @staticmethod
    def _normalize_path(path: str, folder: str = "") -> str:
        raw = str(path or "").strip().replace("\\", "/")
        if folder:
            raw = folder.replace("\\", "/").strip("/") + "/" + raw
        raw = "/".join(part for part in raw.split("/") if part not in ("", "."))
        if ".." in raw.split("/"):
            raise ObsidianError("Obsidian note path contains path traversal")
        if not raw:
            raise ObsidianError("Obsidian note path is empty")
        if not raw.lower().endswith(".md"):
            raw += ".md"
        return raw
