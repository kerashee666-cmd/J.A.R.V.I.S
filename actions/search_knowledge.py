from .obsidian_support import search_knowledge

TOOL = {
    "name": "search_knowledge",
    "description": "Search JARVIS's Obsidian knowledge vault and return ranked source notes.",
    "parameters": {"type": "OBJECT", "properties": {
        "query": {"type": "STRING", "description": "Knowledge search terms"},
        "limit": {"type": "INTEGER", "description": "Maximum notes to return"},
    }, "required": ["query"]},
    "handler": search_knowledge,
    "tier": "core",
    "brief": "Search Obsidian knowledge",
}
