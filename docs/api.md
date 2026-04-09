# API Reference

Two packages expose public APIs: `pageindex` (upstream fork) and `corpusindex` (multi-document layer).

---

## corpusindex

### `CorpusIndex`

```python
from corpusindex import CorpusIndex
```

#### Constructor

```python
CorpusIndex(
    db_path: str | Path = "corpus.db",
    workspace: str | Path = "workspace",
    model: str | None = None,
    api_key: str | None = None,
    client: PageIndexClient | None = None,
)
```

| Parameter | Type | Purpose |
|---|---|---|
| `db_path` | `str \| Path` | SQLite file path — created if absent |
| `workspace` | `str \| Path` | Dir for `PageIndexClient` JSON files — created if absent |
| `model` | `str \| None` | LiteLLM model string; reads `pageindex/config.yaml` if `None` |
| `api_key` | `str \| None` | API key passed to `PageIndexClient`; falls back to env vars if `None` |
| `client` | `PageIndexClient \| None` | Inject an existing client (avoids dual-writer `_meta.json` corruption) |

---

#### `index_document`

```python
index_document(file_path: str | Path) -> str
```

Index a single PDF or Markdown file. Returns `doc_id` (UUID string).

- **Skip** if file hash matches stored hash — no LLM calls, returns existing `doc_id`.
- **Re-index** if file has changed — deletes old workspace files then re-indexes.
- Always returns `str`. Never returns `None`.

```python
doc_id = corpus.index_document("PDF/report.pdf")
```

---

#### `index_folder`

```python
index_folder(
    folder_path: str | Path,
    recursive: bool = True,
    max_workers: int = 4,
) -> list[str]
```

Index all `.pdf` and `.md` files in a folder. Returns list of all `doc_id` strings (new + skipped).

- Uses `ThreadPoolExecutor(max_workers)` for concurrency.
- `recursive=True` uses `rglob`; `recursive=False` uses `glob` (top level only).

```python
doc_ids = corpus.index_folder("PDF/", recursive=True, max_workers=4)
```

---

#### `build_topic_tree`

```python
build_topic_tree(model: str | None = None) -> dict
```

Runs two-phase LLM clustering over all indexed documents. Replaces existing tree atomically.

- Returns the new topic tree as a dict (same structure as `get_topic_tree()`).
- Raises `ValueError` if LLM output is malformed or not all documents are assigned.
- Does NOT modify DB if validation fails — existing tree is preserved.

```python
tree = corpus.build_topic_tree()
```

---

#### `get_topic_tree`

```python
get_topic_tree() -> dict
```

Returns the topic tree. Cached in memory; invalidated after `build_topic_tree()`.

Return structure:
```json
{
  "topics": [
    {
      "node_id": "uuid",
      "title": "Safety Standards",
      "description": "...",
      "level": 1,
      "subtopics": [
        {
          "node_id": "uuid",
          "title": "ATEX Certification",
          "description": "...",
          "level": 2,
          "documents": [
            {"doc_id": "uuid", "doc_name": "ATEX Guide", "file_path": "..."}
          ]
        }
      ]
    }
  ]
}
```

---

#### `list_documents`

```python
list_documents(
    topic: str | None = None,
    subtopic: str | None = None,
    name_like: str | None = None,
    since: str | None = None,
) -> list[dict]
```

Query indexed documents. All filters are optional and combined with AND.

| Parameter | Type | Effect |
|---|---|---|
| `topic` | `str \| None` | Filter by topic title (exact match) |
| `subtopic` | `str \| None` | Filter by subtopic title (exact match, scoped under `topic` if both given) |
| `name_like` | `str \| None` | SQL `LIKE` pattern on `doc_name` (e.g. `"%explosion%"`) |
| `since` | `str \| None` | ISO datetime string — only docs indexed at or after this time |

Returns list of dicts with keys: `doc_id`, `doc_name`, `file_path`, `file_type`, `page_count`, `doc_description`, `subtopic_id`, `indexed_at`.

```python
docs = corpus.list_documents(topic="Safety Standards", name_like="%ATEX%")
```

---

#### `get_document_structure`

```python
get_document_structure(doc_id: str) -> dict
```

Returns the full hierarchical structure (table of contents tree) for a document. Delegates to `PageIndexClient`.

```python
structure = corpus.get_document_structure(doc_id)
```

---

#### `get_page_content`

```python
get_page_content(doc_id: str, page_range: str) -> str
```

Returns page content for a range. `page_range` format: `"1"` (single), `"1-5"` (range). Delegates to `PageIndexClient`.

```python
text = corpus.get_page_content(doc_id, "1-3")
```

---

#### `delete_document`

```python
delete_document(doc_id: str) -> None
```

Removes a document from both SQLite and the `PageIndexClient` workspace. Cleans up `{workspace}/{doc_id}.json` and patches `_meta.json`.

```python
corpus.delete_document(doc_id)
```

---

#### `close`

```python
close() -> None
```

Closes the SQLite connection. Always call when done, or use as context manager:

```python
with CorpusIndex(...) as corpus:
    corpus.index_folder("PDF/")
```

---

---

## pageindex (Upstream Fork)

### `PageIndexClient`

```python
from pageindex import PageIndexClient
```

#### Constructor

```python
PageIndexClient(
    api_key: str,
    model: str,
    retrieve_model: str,
    workspace: str | Path,
)
```

---

#### `index`

```python
index(file_path: str, mode: str = "auto") -> str
```

Index a single file. Returns UUID string `doc_id`. Modes: `"auto"`, `"pdf"`, `"markdown"`.

After indexing, `self.documents[doc_id]` contains: `doc_name`, `doc_description`, `page_count` (or `line_count` for markdown). The `structure` and `pages` keys are popped after saving.

---

#### `retrieve`

```python
retrieve(query: str, doc_ids: list[str] | None = None) -> dict
```

Agentic retrieval over indexed documents. `doc_ids=None` searches all indexed docs.

---

#### `get_document`

```python
get_document(doc_id: str) -> dict
```

Returns document metadata from `self.documents[doc_id]`.

---

### Standalone Functions

```python
from pageindex import page_index, md_to_tree
from pageindex import get_document, get_document_structure, get_page_content
```

| Function | Signature | Returns |
|---|---|---|
| `page_index(file_path, **kwargs)` | `(str, **config_overrides) -> dict` | Raw structure tree dict |
| `md_to_tree(md_path, **kwargs)` | `(str, **config_overrides) -> dict` | Structure tree from Markdown |
| `get_document(doc_id, workspace)` | `(str, str) -> dict` | Document metadata from workspace JSON |
| `get_document_structure(doc_id, workspace)` | `(str, str) -> dict` | Full node tree |
| `get_page_content(doc_id, workspace, page_range)` | `(str, str, str) -> str` | Page text |
