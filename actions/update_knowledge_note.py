from .obsidian_support import update_knowledge_note

TOOL = {
    "name": "update_knowledge_note",
    "description": "Update an existing Obsidian knowledge note while preserving content.",
    "parameters": {"type": "OBJECT", "properties": {
        "path": {"type": "STRING"},
        "content": {"type": "STRING"},
        "preserve": {"type": "BOOLEAN"},
        "confirm_overwrite": {"type": "BOOLEAN"},
    }, "required": ["path", "content", "confirm_overwrite"]},
    "handler": update_knowledge_note,
    "tier": "extra",
}
