# Conventions

Observed patterns from the actual codebase. Follow these when adding code.

---

## Package Layout

- `pageindex/` — upstream fork. **Do not modify.** Treat as a dependency.
- `corpusindex/` — new multi-document layer. All new features go here.
- New top-level packages must import from `pageindex.*` (external package style), not `..pageindex.*` (relative parent import).

---

## File Placement Rules

| What | Where |
|---|---|
| New multi-doc features | `corpusindex/` |
| DB access | `corpusindex/corpus_db.py` only — no SQL in `corpus.py` or `corpus_tree.py` |
| LLM calls | `corpusindex/corpus_tree.py` only (for tree building) or via `pageindex/utils.py` |
| Orchestration | `corpusindex/corpus.py` |
| LLM prompts | Inline strings in the function that uses them — no external template files |
| CLI entry points | Root-level `run_*.py` scripts |
| Sample notebooks | `cookbook/` |
| Integration examples | `examples/` |

---

## Import Style

**Within `corpusindex/`** — use relative imports:
```python
from .corpus_db import CorpusDB          # intra-package: relative
from .corpus_tree import build_topic_tree
```

**Accessing `pageindex` from `corpusindex/`** — absolute only:
```python
from pageindex.client import PageIndexClient   # cross-package: absolute
from pageindex.utils import llm_completion
```

**Never use relative parent imports** (`from ..pageindex import ...`) — the packages are peers, not nested.

---

## Naming Conventions

- `_method_name` / `_variable` — private, not part of public API
- `ClassName` — PascalCase classes
- `function_name` / `variable_name` — snake_case everywhere else
- DB method verbs: `upsert_*`, `delete_*`, `list_*`, `get_*`, `replace_*`
- Public API verbs: `index_*`, `build_*`, `get_*`, `list_*`, `delete_*`, `close`

---

## Return Type Discipline

- All index/mutation methods return a concrete value, never `None` as a sentinel.
  - `index_document()` always returns `str` (doc_id) — whether new, updated, or unchanged.
  - `index_folder()` always returns `list[str]` — empty list if nothing indexed.
- Optional[T] only for genuine absence (e.g., `page_count` for markdown files).

---

## Database Patterns

- All multi-statement mutations use `with self.conn:` (auto-commit/rollback context manager):
  ```python
  with self.conn:
      self.conn.execute("DELETE ...")
      self.conn.execute("INSERT ...")   # rolled back if second fails
  ```
- Single-statement reads/writes: `self.conn.execute(...)` directly.
- Always insert parent nodes before child nodes (level 1 before level 2, etc.) to satisfy FK constraints.
- `ON DELETE CASCADE` is enabled for `corpus_nodes` self-reference — deleting a root node removes all its children.
- `ON DELETE SET NULL` for `documents.subtopic_id` — deleting a node does not lose the document record.

---

## LLM Prompt Patterns

- Use integer indices (0, 1, 2…) — not UUIDs — in prompts when you need LLM to reference items.
- Map Python-side: assign UUIDs **before** the LLM call; translate LLM integer index → UUID in post-processing.
- Phase pattern for complex LLM tasks: Phase 1 = structure/taxonomy (no item references), Phase 2 = per-item classification (smaller focused call). See `corpus_tree.py`.
- Always validate LLM JSON output (`json.loads` + structural checks) before any DB write.
- Use integer batch size of 20 for taxonomy generation with large doc sets.

---

## Config Access

- **In `pageindex/`**: Use `ConfigLoader` from `pageindex/utils.py`.
- **In `corpusindex/`**: Use `yaml.safe_load` directly on the file path. Do NOT use `ConfigLoader` — it rejects unknown keys.

```python
# Correct for corpusindex:
import yaml
from pathlib import Path
import pageindex
config_path = Path(pageindex.__file__).parent / "config.yaml"
with open(config_path) as f:
    config = yaml.safe_load(f)
model = config.get("model", "gpt-4o")
```

---

## Threading Rules

- `index_folder()` uses `ThreadPoolExecutor(max_workers=max_workers)` for concurrent PDF indexing.
- `PageIndexClient.index()` is wrapped with `threading.Lock` (`self._meta_lock`) because `_meta.json` read-mutate-write is not atomic.
- `ThreadPoolExecutor(max_workers=8)` in `_classify_documents()` for concurrent LLM classification calls.
- Do not share a single `CorpusIndex` instance across processes — use separate `db_path` or serialize access.

---

## Anti-Patterns

| Anti-pattern | Why it fails |
|---|---|
| `from ..pageindex import ...` | Invalid — `corpusindex` and `pageindex` are peer packages |
| Using `ConfigLoader` in `corpusindex/` | Rejects any key not in its known-keys list; blows up on corpus-specific config |
| Calling `db.replace_topic_tree()` in pieces | Leaves DB in partial state on failure — must be one atomic call |
| Passing UUIDs through LLM prompts | LLM hallucinates or corrupts UUID strings — use integer indices instead |
| Calling `self._client.index()` without `_meta_lock` | Race condition corrupts `_meta.json` when `index_folder()` runs concurrently |
| Modifying `pageindex/__init__.py` | Breaks upstream merge path — all new exports go in `corpusindex/__init__.py` |
| Storing `structure` or `pages` after client.index() | `PageIndexClient._save_doc()` pops these from `self.documents[doc_id]` permanently |
