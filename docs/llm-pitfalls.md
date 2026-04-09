# LLM Pitfalls

Common mistakes LLMs make when developing this codebase.
Read this before making changes. Maintained via `/add-pitfall`.

---

## P1 — Using `ConfigLoader` in `corpusindex/`

**Mistake:** Importing and using `ConfigLoader` from `pageindex.utils` inside `corpusindex/` code.

**Why it fails:** `ConfigLoader` rejects any key not in its internal known-keys whitelist. Adding corpusindex-specific config keys raises a `ValueError` immediately.

**Fix:** Use `yaml.safe_load` directly:
```python
import yaml, pageindex
from pathlib import Path
with open(Path(pageindex.__file__).parent / "config.yaml") as f:
    config = yaml.safe_load(f)
```

---

## P2 — Passing UUIDs Through LLM Prompts

**Mistake:** Putting `doc_id` UUID strings in LLM prompts and asking the model to reference or output them.

**Why it fails:** LLMs hallucinate or subtly corrupt UUID strings. The returned UUID may differ by one character, causing silent DB lookup failures.

**Fix:** Use integer indices in prompts. Assign UUIDs in Python before the LLM call, then map integer → UUID in post-processing. See `corpus_tree.py` Phase 2.

---

## P3 — `index_document()` Returning `None`

**Mistake:** Writing logic that handles `index_document()` returning `None` for "already indexed" or "error" cases.

**Why it fails:** `index_document()` always returns `str` — the `doc_id` — regardless of whether the file was newly indexed, skipped (same hash), or re-indexed after modification. There is no `None` path.

---

## P4 — Calling Individual DB Mutations Instead of `replace_topic_tree()`

**Mistake:** Clearing the topic tree by deleting nodes, then inserting new nodes in separate statements.

**Why it fails:** Between the delete and insert, the DB is in an invalid partial state. Any failure leaves orphaned or missing records. The `replace_topic_tree()` method wraps the entire operation in a single `with self.conn:` atomic transaction — that is the only correct path.

---

## P5 — Modifying `pageindex/__init__.py`

**Mistake:** Adding new exports or imports to `pageindex/__init__.py`.

**Why it fails:** `pageindex/` is a forked upstream package. Any modifications create a merge conflict with upstream changes and defeat the architectural separation. New exports must go in `corpusindex/__init__.py`.

---

## P6 — Calling `client.index()` Without `_meta_lock`

**Mistake:** Adding concurrency to `index_document()` calls without the `threading.Lock` guard on `PageIndexClient.index()`.

**Why it fails:** `PageIndexClient._save_meta()` does a read-mutate-write on `_meta.json`, which is not atomic. Concurrent calls without the lock corrupt the metadata file. Always acquire `self._meta_lock` before calling `self._client.index()`.

---

## P7 — Expecting `structure` or `pages` in `client.documents[doc_id]` After Indexing

**Mistake:** Reading `client.documents[doc_id]["structure"]` or `["pages"]` after calling `client.index()`.

**Why it fails:** `PageIndexClient._save_doc()` pops both keys from the in-memory dict after writing to disk. After `index()` returns, only `doc_name`, `doc_description`, `page_count` (or `line_count`) remain in `self.documents[doc_id]`.

---

## P8 — Using Relative Parent Imports Between Packages

**Mistake:** `from ..pageindex import ...` inside `corpusindex/`.

**Why it fails:** `corpusindex` and `pageindex` are peer packages at the same level — neither is a sub-package of the other. Use absolute imports: `from pageindex.client import PageIndexClient`.
