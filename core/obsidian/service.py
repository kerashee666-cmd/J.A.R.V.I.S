"""Shared construction helpers for Obsidian JARVIS services."""
from __future__ import annotations

import threading

from memory.config_manager import get_obsidian_config, reveal_obsidian_api_key
from .bridge import ObsidianMemoryBridge
from .client import ObsidianClient, ObsidianError
from .knowledge import ObsidianKnowledgeService


_lock = threading.Lock()
_knowledge = None
_bridge = None
_fingerprint = None


def get_obsidian_service():
    """Return the cached knowledge and memory bridge, reloading changed config."""
    global _knowledge, _bridge, _fingerprint
    cfg = get_obsidian_config()
    api_key = reveal_obsidian_api_key(cfg.get("api_key") or "")
    fingerprint = (
        cfg.get("enabled"),
        cfg.get("base_url"),
        bool(api_key),
        cfg.get("vault_path"),
        cfg.get("verify_tls"),
    )
    with _lock:
        if _knowledge is not None and fingerprint == _fingerprint:
            return _knowledge, _bridge
        if _knowledge is not None:
            try:
                _knowledge.close()
            except Exception:
                pass
        client = ObsidianClient(
            base_url=cfg.get("base_url") or "https://127.0.0.1:27124",
            api_key=api_key,
            verify_tls=bool(cfg.get("verify_tls", False)),
        )
        knowledge = ObsidianKnowledgeService(
            client=client,
            vault_path=cfg.get("vault_path") or "",
        )
        bridge = ObsidianMemoryBridge(knowledge)
        _knowledge = knowledge
        _bridge = bridge
        _fingerprint = fingerprint
        return knowledge, bridge
