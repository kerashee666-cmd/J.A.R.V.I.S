from .obsidian_support import retrieve_project_history

TOOL = {
    "name": "retrieve_project_history",
    "description": "Retrieve Obsidian project decisions, discoveries and milestone notes.",
    "parameters": {"type": "OBJECT", "properties": {
        "project": {"type": "STRING"},
        "limit": {"type": "INTEGER"},
    }, "required": ["project"]},
    "handler": retrieve_project_history,
    "tier": "core",
}
