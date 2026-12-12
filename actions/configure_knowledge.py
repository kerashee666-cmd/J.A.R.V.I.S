"""Configure the Obsidian knowledge integration."""
from memory.config_manager import save_obsidian_config
from core.obsidian.client import ObsidianClient, ObsidianError


def configure_knowledge(parameters=None, **_):
    params = parameters or {}
    values = {}
    for key in (
        "enabled", "base_url", "api_key", "vault_name", "vault_path",
        "daily_folder", "knowledge_folder", "auto_note", "verify_tls",
    ):
        if key in params:
            values[key] = params[key]

    if "base_url" in values:
        try:
            ObsidianClient._validate_url(str(values["base_url"]))
        except ObsidianError as exc:
            return f"Configuration rejected: {exc}"
    saved = save_obsidian_config(values)
    if saved.get("enabled") and not saved.get("api_key"):
        return "Obsidian is enabled, but no API key is configured."
    return "Obsidian knowledge configuration saved."


TOOL = {
    "name": "configure_knowledge",
    "description": "Configure JARVIS's Obsidian REST vault connection and memory policy.",
    "parameters": {"type": "OBJECT", "properties": {
        "enabled": {"type": "BOOLEAN"},
        "base_url": {"type": "STRING", "description": "Loopback-only REST API URL"},
        "api_key": {"type": "STRING"},
        "vault_name": {"type": "STRING"},
        "vault_path": {"type": "STRING", "description": "Local vault folder for fallback indexing"},
        "daily_folder": {"type": "STRING"},
        "knowledge_folder": {"type": "STRING"},
        "auto_note": {"type": "BOOLEAN"},
        "verify_tls": {"type": "BOOLEAN"},
    }},
    "handler": configure_knowledge,
    "tier": "extra",
}
