"""Localhost-only client for Obsidian Local REST API."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx


class ObsidianError(RuntimeError):
    pass


class ObsidianClient:
    _LOOPBACK = {"localhost", "127.0.0.1", "::1"}

    def __init__(
        self,
        base_url: str = "https://127.0.0.1:27124",
        api_key: str = "",
        timeout: float = 5.0,
        verify_tls: bool = False,
        transport=None,
    ) -> None:
        self.base_url = self._validate_url(base_url)
        self.api_key = str(api_key or "")
        self.timeout = timeout
        headers = {}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        self._client = httpx.Client(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout,
            verify=verify_tls,
            transport=transport,
        )

    @classmethod
    def _validate_url(cls, raw: str) -> str:
        value = str(raw or "").strip()
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https"):
            raise ObsidianError("Obsidian REST URL must use HTTP or HTTPS")
        host = (parsed.hostname or "").lower()
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host in cls._LOOPBACK
        if not loopback:
            raise ObsidianError("Obsidian REST URL must point to localhost")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ObsidianError("Obsidian REST URL contains unsupported components")
        return value.rstrip("/")

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, **kwargs):
        if not self.api_key:
            raise ObsidianError("Obsidian API key is not configured")
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise ObsidianError("Obsidian REST API timed out") from exc
        except httpx.RequestError as exc:
            raise ObsidianError("Obsidian is closed or the REST API is unavailable") from exc
        if response.status_code in (401, 403):
            raise ObsidianError("Obsidian REST API authentication failed")
        if response.status_code == 404:
            raise ObsidianError("Obsidian resource was not found")
        if response.status_code >= 400:
            raise ObsidianError(
                f"Obsidian REST API returned HTTP {response.status_code}"
            )
        return response

    def status(self) -> dict:
        response = self._request("GET", "/")
        try:
            return response.json()
        except ValueError:
            return {"status": "ok"}

    def list_files(self) -> list[str]:
        response = self._request("GET", "/vault/")
        data = response.json()
        if isinstance(data, list):
            return [str(item.get("path", item)) if isinstance(item, dict) else str(item)
                    for item in data]
        if isinstance(data, dict):
            files = data.get("files")
            if isinstance(files, list):
                return [str(item) for item in files]
        return []

    def read_note(self, path: str) -> str:
        safe = self._safe_vault_path(path)
        response = self._request("GET", "/vault/" + quote(safe, safe="/"))
        return response.text

    def create_note(self, path: str, content: str) -> dict:
        safe = self._safe_vault_path(path)
        response = self._request(
            "PUT",
            "/vault/" + quote(safe, safe="/"),
            content=str(content or "").encode("utf-8"),
            headers={"Content-Type": "text/markdown"},
        )
        return self._json_or_status(response)

    def append_note(self, path: str, content: str) -> dict:
        safe = self._safe_vault_path(path)
        response = self._request(
            "POST",
            "/vault/" + quote(safe, safe="/"),
            content=str(content or "").encode("utf-8"),
            headers={"Content-Type": "text/markdown"},
        )
        return self._json_or_status(response)

    def update_note(self, path: str, content: str) -> dict:
        return self.create_note(path, content)

    def delete_note(self, path: str) -> dict:
        safe = self._safe_vault_path(path)
        response = self._request("DELETE", "/vault/" + quote(safe, safe="/"))
        return self._json_or_status(response)

    def search(self, query: str, limit: int = 20) -> list[dict]:
        response = self._request(
            "POST",
            "/search/simple/",
            params={"query": str(query or "")},
        )
        try:
            data = response.json()
        except ValueError:
            return []
        if not isinstance(data, list):
            return []
        return data[:max(1, min(int(limit), 100))]

    def tags(self) -> list[str]:
        try:
            response = self._request("GET", "/tags/")
            data = response.json()
        except ObsidianError:
            return []
        if isinstance(data, list):
            return [str(item) for item in data]
        if isinstance(data, dict) and isinstance(data.get("tags"), list):
            return [str(item) for item in data["tags"]]
        return []

    @staticmethod
    def _safe_vault_path(path: str) -> str:
        raw = str(path or "").strip().replace("\\", "/")
        while raw.startswith("/"):
            raw = raw[1:]
        candidate = Path(raw)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ObsidianError("Obsidian note path contains path traversal")
        if not raw or "\x00" in raw:
            raise ObsidianError("Obsidian note path is empty or invalid")
        if not raw.lower().endswith(".md"):
            raw += ".md"
        return raw

    @staticmethod
    def _json_or_status(response) -> dict:
        try:
            data = response.json()
            return data if isinstance(data, dict) else {"status": "ok"}
        except ValueError:
            return {"status": "ok"}
