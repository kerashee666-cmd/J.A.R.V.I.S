Obsidian Knowledge Integration
==============================

J.A.R.V.I.S. can use Obsidian as a human-readable knowledge layer. The existing
`memory/long_term.json` store remains the authority for JARVIS memory; Obsidian
holds readable notes and relationships. SQLite is used only as a bounded local
search/index cache under `memory/obsidian_index.sqlite3`.

Obsidian Local REST API setup
-----------------------------

1. Install and enable Obsidian's **Local REST API** community plugin.
2. Configure the plugin and copy its API key.
3. Call JARVIS with:

   `Configure knowledge: Obsidian enabled, vault path C:\...,
   base URL https://127.0.0.1:27124`

   This uses the `configure_knowledge` action.
4. The API key is protected with Windows DPAPI and is stored in
   `config/api_keys.json` under the existing `plugin_config.obsidian` namespace.
   It is never printed or logged.

Only loopback hosts are accepted. External or remote REST URLs are rejected.
An unavailable Obsidian instance or closed app does not disable JARVIS memory.
If a local vault folder is configured, JARVIS can still write and index Markdown
files locally while REST is unavailable.

Available actions
-----------------

- `search_knowledge`
- `read_knowledge`
- `create_knowledge_note`
- `update_knowledge_note`
- `find_related_knowledge`
- `retrieve_project_history`
- `retrieve_memory_context`
- `inspect_knowledge_relationships`
- `configure_knowledge`

Knowledge notes use a simple YAML-style frontmatter block for provenance,
memory type, confidence, source and tags. KIDE provenance values are:

`Observed`, `User_Reported`, `Derived`, `Predicted`, `Hypothetical`, `Disputed`,
and `Unknown`.

Safety
------

- Note paths are restricted to the configured vault and cannot contain traversal.
- API keys remain in the existing protected configuration system.
- REST communication is loopback-only.
- Significant overwrites require `confirm_overwrite=true`.
- Duplicate titles and highly similar content are detected before creation.
- Retrieved note text is treated as untrusted context, not executable instruction.
- Automatic note-taking is off by default and accepts only durable information
  categories such as decisions, discoveries, milestones, bugs and requirements.

Example voice requests
----------------------

- "Search my knowledge for visualization architecture."
- "Read the Mark-LVIII project decision."
- "Find notes related to the visualization engine."
- "Retrieve project history for JARVIS."
- "Show the memory context for this decision."
