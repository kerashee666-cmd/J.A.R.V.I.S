Obsidian Integration Implementation Plan
========================================

Audit result
------------

The current repository does not contain an Obsidian integration or a general
KIDE provenance implementation. Its existing memory model is:

- `memory/long_term.json`: persistent episodic session summaries and semantic
  facts, preferences, projects, relationships, wishes and notes.
- `memory/memory_manager.py`: prompt formatting, lexical recall and memory
  updates.
- `memory/config_manager.py`: one local configuration file with a plugin-config
  namespace and DPAPI/OS-key secret protection.
- `presence/session_store.py`: SQLite for presence and biometric state only.
- `gui/spatial/domain_graph.py`: a validated in-memory domain graph. It is not
  currently a persisted knowledge graph.
- `core/action_loader.py`: automatic discovery of actions with module-level
  `TOOL` declarations.
- `core/situation.py` and background task tools: lightweight integration
  points for current context and asynchronous work.
- `core/secretstore.py`: the existing secure storage primitive.
- `gui/visualization_panel.py`: the existing visual surface for runtime data.

Implementation boundaries
-------------------------

1. Add a modular `core/obsidian/` package.
   - A localhost-only Local REST API client.
   - Configuration and protected API-key helpers.
   - A Markdown knowledge service.
   - A lightweight SQLite cache/index for fast incremental retrieval.
   - A memory bridge that preserves the JSON memory store as the user-memory
     authority and keeps Obsidian as the human-readable long-term layer.

2. Do not replace or migrate `memory/long_term.json`.
   - Existing category and entry shapes remain backward compatible.
   - New provenance and relationship fields are added to entries only when a
     bridge write is made.
   - Session summaries remain episodic memory.
   - Identity, preferences, projects and relationships remain semantic memory.
   - Reusable instructions remain procedural memory.
   - In-flight conversation state remains in working memory.

3. Introduce KIDE provenance in a backward-compatible metadata block:
   - `Observed`
   - `User_Reported`
   - `Derived`
   - `Predicted`
   - `Hypothetical`
   - `Disputed`
   - `Unknown`

   A note or memory entry never upgrades to `Observed` or changes provenance
   unless an explicit local source establishes that status.

4. Add action modules under `actions/`:
   - `search_knowledge`
   - `read_knowledge`
   - `create_knowledge_note`
   - `update_knowledge_note`
   - `find_related_knowledge`
   - `retrieve_project_history`
   - `retrieve_memory_context`
   - `inspect_knowledge_relationships`

   They use the existing action registry and never introduce an independent
   command interpreter.

5. Keep Obsidian optional.
   - The REST client accepts only loopback hosts.
   - Connection failures return structured, recoverable results.
   - JARVIS continues using local memory and session context if Obsidian is
     unavailable.
   - Writes verify the resulting note or API response before reporting success.

6. Incremental implementation

   Phase A - Local REST and Markdown service:
   - protected configuration
   - secure localhost URL validation
   - note CRUD and folders
   - search, metadata, tags and link discovery
   - unavailable and authentication error handling

   Phase B - Knowledge index:
   - SQLite FTS or deterministic lexical indexing
   - incremental vault rescan
   - duplicate detection
   - relevance ranking
   - backlinks and outgoing wikilinks

   Phase C - Memory bridge:
   - memory selection policy
   - KIDE provenance
   - duplicate/contradiction checks
   - Obsidian note synchronization
   - provenance, source and confidence metadata

   Phase D - Retrieval and actions:
   - grounded context assembly
   - project history
   - relationship inspection
   - action registration and tests

   Phase E - HUD:
   - status and search panel using existing Qt widgets
   - note preview and relationship display
   - no separate GUI framework

   Phase F - Verification:
   - mocked API tests
   - path traversal and credential tests
   - duplicate and provenance tests
   - unavailable Obsidian tests
   - moderately large vault performance test
   - existing visualization and presence regressions
