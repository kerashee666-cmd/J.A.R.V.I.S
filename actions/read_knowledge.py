from .obsidian_support import read_knowledge

TOOL = {
    "name": "read_knowledge",
    "description": "Read a Markdown note from JARVIS's configured Obsidian knowledge vault.",
    "parameters": {"type": "OBJECT", "properties": {
        "path": {"type": "STRING", "description": "Vault-relative Markdown note path"},
    }, "required": ["path"]},
    "handler": read_knowledge,
    "tier": "core",
}
