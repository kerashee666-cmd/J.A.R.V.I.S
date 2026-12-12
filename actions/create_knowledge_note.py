from .obsidian_support import create_knowledge_note

TOOL = {
    "name": "create_knowledge_note",
    "description": "Create or carefully update a meaningful JARVIS knowledge note in Obsidian.",
    "parameters": {"type": "OBJECT", "properties": {
        "title": {"type": "STRING"},
        "content": {"type": "STRING"},
        "folder": {"type": "STRING"},
        "provenance": {"type": "STRING", "description": "Observed | User_Reported | Derived | Predicted | Hypothetical | Disputed | Unknown"},
        "confidence": {"type": "NUMBER"},
        "source": {"type": "STRING"},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "confirm_overwrite": {"type": "BOOLEAN"},
    }, "required": ["title", "content"]},
    "handler": create_knowledge_note,
    "tier": "extra",
}
