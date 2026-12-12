from .obsidian_support import inspect_knowledge_relationships

TOOL = {
    "name": "inspect_knowledge_relationships",
    "description": "Inspect Obsidian tags, outgoing links and backlinks for a note or vault graph.",
    "parameters": {"type": "OBJECT", "properties": {
        "path": {"type": "STRING"},
    }},
    "handler": inspect_knowledge_relationships,
    "tier": "extra",
}
