from .obsidian_support import find_related_knowledge

TOOL = {
    "name": "find_related_knowledge",
    "description": "Find backlinks and outgoing wikilink relationships for an Obsidian note.",
    "parameters": {"type": "OBJECT", "properties": {
        "path": {"type": "STRING"},
        "limit": {"type": "INTEGER"},
    }, "required": ["path"]},
    "handler": find_related_knowledge,
    "tier": "extra",
}
