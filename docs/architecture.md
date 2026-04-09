# Architecture

## System Overview

```
┌─────────────────────────────────────────────────────────┐
│                    corpusindex/                          │
│                                                         │
│  CorpusIndex ──► CorpusDB (SQLite)                      │
│       │               corpus_nodes (adjacency list)     │
│       │               documents (metadata + hash)       │
│       │                                                 │
│       ├──► corpus_tree ──► LLM (Phase 1: taxonomy)      │
│       │                ──► LLM (Phase 2: classify docs) │
│       │                                                 │
│       └──► PageIndexClient (delegate: structure, pages) │
└─────────────────────────────────────────────────────────┘
                          │
┌─────────────────────────▼───────────────────────────────┐
│                    pageindex/                           │
│                                                         │
│  PageIndexClient ──► page_index / md_to_tree            │
│                           │                             │
│                     LLM pipeline:                       │
│                     1. TOC detection (check_toc)        │
│                     2. TOC parsing / fallback gen       │
│                     3. Verification + repair loop       │
│                     4. Recursive node splitting         │
│                     5. Summaries + descriptions         │
│                           │                             │
│                     workspace/{doc_id}.json             │
│                     workspace/_meta.json                │
└─────────────────────────────────────────────────────────┘
```

---

## Key Components

### `corpusindex/` package

| Component | Responsibility | File |
|---|---|---|
| `CorpusIndex` | Orchestrator: folder walk, SHA-256 change detection, concurrent indexing, topic tree lifecycle, query API | [corpusindex/corpus.py](../corpusindex/corpus.py) |
| `CorpusDB` | SQLite persistence: two-table schema, atomic tree replacement, filtered queries | [corpusindex/corpus_db.py](../corpusindex/corpus_db.py) |
| `build_topic_tree` | Two-phase LLM clustering: Phase 1 (taxonomy titles only) → Phase 2 (per-doc classification) | [corpusindex/corpus_tree.py](../corpusindex/corpus_tree.py) |

### `pageindex/` package (upstream)

| Component | Responsibility | File |
|---|---|---|
| `PageIndexClient` | High-level facade: `index()`, `get_document_structure()`, `get_page_content()`. Lazy-loads workspace JSON. | [pageindex/client.py](../pageindex/client.py) |
| `page_index` | Full PDF → tree pipeline: TOC detection, tree construction, verification loop, recursive node splitting | [pageindex/page_index.py](../pageindex/page_index.py) |
| `md_to_tree` | Markdown → tree pipeline: header regex parsing, optional thinning, summaries | [pageindex/page_index_md.py](../pageindex/page_index_md.py) |
| `retrieve.py` | Three agent-facing tool functions: `get_document`, `get_document_structure`, `get_page_content` | [pageindex/retrieve.py](../pageindex/retrieve.py) |
| `utils.py` | `llm_completion`, `llm_acompletion` (LiteLLM), `ConfigLoader`, `JsonLogger`, PDF extractors | [pageindex/utils.py](../pageindex/utils.py) |

---

## SQLite Schema (`CorpusDB`)

```sql
CREATE TABLE corpus_nodes (
    node_id    TEXT PRIMARY KEY,
    parent_id  TEXT REFERENCES corpus_nodes(node_id) ON DELETE CASCADE,
    level      INTEGER NOT NULL,   -- 1 = topic, 2 = subtopic
    title      TEXT NOT NULL,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE documents (
    doc_id        TEXT PRIMARY KEY,       -- UUID from PageIndexClient
    file_path     TEXT NOT NULL UNIQUE,
    file_hash     TEXT NOT NULL,          -- SHA-256 for change detection
    doc_name      TEXT NOT NULL,
    file_type     TEXT NOT NULL,          -- 'pdf' or 'md'
    page_count    INTEGER,                -- NULL for Markdown
    doc_description TEXT,
    subtopic_id   TEXT REFERENCES corpus_nodes(node_id) ON DELETE SET NULL,
    indexed_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_doc_subtopic ON documents(subtopic_id);
```

`corpus_nodes` is a self-referential adjacency list. Currently 2 levels (topic → subtopic). Adding a 3rd level requires only a prompt change — the schema is already open to N levels.

---

## Data Flow

### Single document (pageindex)
```
PDF file
  → page_index() 
      → get_page_tokens()             # PyMuPDF text + token counts per page
      → check_toc()                   # LLM: detect TOC in first N pages
      → meta_processor()              # LLM: parse + verify TOC (3-mode escalation)
      → process_large_node_recursively()  # split nodes > threshold
      → write_node_id() / add_node_text() / generate_summaries()
  → dict: {doc_name, doc_description, structure: [...]}
  → PageIndexClient._save_doc()       # writes {doc_id}.json + _meta.json
```

### Folder indexing (corpusindex)
```
Folder path
  → CorpusIndex.index_folder()
      → ThreadPoolExecutor (max_workers=4)
          → index_document() per PDF
              → SHA-256 hash → DB lookup → skip if unchanged
              → PageIndexClient.index()   # full pipeline above
              → CorpusDB.upsert_document()
  → list[doc_id]

  → CorpusIndex.build_topic_tree()
      → corpus_tree.build_topic_tree()
          → Phase 1: LLM generates taxonomy (no doc_ids in output)
          → Phase 2: ThreadPoolExecutor — classify each doc concurrently
      → validate: all doc_ids assigned
      → CorpusDB.replace_topic_tree()   # single atomic transaction
  → nested topic tree dict
```

---

## Key Design Decisions

| Decision | Rationale |
|---|---|
| `corpusindex/` as separate package from `pageindex/` | Keeps upstream fork pristine; changes to `corpusindex/` don't risk breaking `pageindex/` |
| SHA-256 change detection (not mtime) | File modification time is unreliable across OS, copy operations, and network drives |
| Two-phase LLM taxonomy (no doc_ids in Phase 1) | Eliminates UUID hallucination/corruption — LLM never sees UUIDs, integers used for classification then mapped back |
| Atomic `replace_topic_tree()` single transaction | Topic tree is rebuilt destructively; rollback on any failure preserves the previous state |
| `PageIndexClient` optional DI | Prevents dual-writer `_meta.json` corruption when multiple instances share a workspace |
| Structure JSON in workspace files, metadata in SQLite | Avoids duplicating large blobs in SQLite; `page_count` / `doc_description` are small and queryable |

---

## What NOT to Confuse

- **`get_document_structure` in `retrieve.py`** takes `(documents: dict, doc_id)` — the raw `documents` dict from `PageIndexClient`. **`PageIndexClient.get_document_structure(doc_id)`** wraps this for you. Don't call the raw function unless building a custom agent.
- **`page_count` vs `line_count`**: PDFs use `page_count`, Markdown uses `line_count`. Both are stored as `page_count` in `CorpusDB` (Markdown stores `None`).
- **`pageindex/config.yaml` keys**: `ConfigLoader` raises `ValueError` for any unknown key. Do not add corpusindex-specific config here. `CorpusIndex` reads this file with `yaml.safe_load` directly.
- **Workspace `_meta.json` does NOT contain structure**: structure is in `{doc_id}.json` and is lazy-loaded. `_meta.json` only has name, description, path, page_count.

## Out of Scope

- No HTTP server or REST API
- No vector embeddings or semantic search (vectorless by design)
- No authentication or multi-user support
- No streaming document ingestion
