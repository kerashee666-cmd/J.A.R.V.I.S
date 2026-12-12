from .obsidian_support import retrieve_memory_context

TOOL = {
    "name": "retrieve_memory_context",
    "description": "Retrieve grounded Obsidian and JARVIS memory context for reasoning.",
    "parameters": {"type": "OBJECT", "properties": {
        "query": {"type": "STRING"},
        "limit": {"type": "INTEGER"},
    }, "required": ["query"]},
    "handler": retrieve_memory_context,
    "tier": "core",
}
