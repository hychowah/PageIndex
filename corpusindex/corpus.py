"""
corpus.py — CorpusIndex: multi-document folder indexing layer for PageIndex.

Sits on top of PageIndexClient and adds:
  - Folder walking with incremental indexing (SHA-256 hash skip)
  - Concurrent PDF indexing via ThreadPoolExecutor
  - SQLite-backed metadata + topic tree (corpus_db.py)
  - Two-phase LLM topic clustering (corpus_tree.py)
  - Filtered document queries (by topic, subtopic, name, date)
"""

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from pageindex.client import PageIndexClient
from .corpus_db import CorpusDB
from . import corpus_tree as _tree_module


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _file_hash(file_path: str | Path) -> str:
    """Compute SHA-256 of a file using 64 KB streaming chunks."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_default_model(config_path: Path) -> Optional[str]:
    """Read the 'model' key from config.yaml via yaml.safe_load."""
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        return cfg.get("model") if isinstance(cfg, dict) else None
    except (OSError, yaml.YAMLError):
        return None


# ---------------------------------------------------------------------------
# CorpusIndex
# ---------------------------------------------------------------------------

class CorpusIndex:
    """
    Multi-document index layer on top of PageIndexClient.

    Usage
    -----
    corpus = CorpusIndex(db_path="corpus.db", workspace="corpus_workspace")
    corpus.index_folder("path/to/pdfs/", recursive=True)
    corpus.build_topic_tree()

    tree   = corpus.get_topic_tree()
    docs   = corpus.list_documents(topic="Safety Standards")
    struct = corpus.get_document_structure(doc_id)
    text   = corpus.get_page_content(doc_id, "1-3")
    """

    def __init__(
        self,
        db_path: str = "corpus.db",
        workspace: str = "corpus_workspace",
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        client: Optional[PageIndexClient] = None,
    ):
        """
        Parameters
        ----------
        db_path   : Path to the SQLite database file.
        workspace : Directory for PageIndexClient's workspace JSON files.
        model     : LiteLLM model string. Reads pageindex/config.yaml default if None.
        api_key   : OpenAI-compatible API key (sets OPENAI_API_KEY if provided).
        client    : Optional externally constructed PageIndexClient (dependency
                    injection). When provided, `workspace`, `model`, and
                    `api_key` are ignored for client construction — eliminating
                    dual-writer _meta.json corruption in multi-instance setups.
        """
        import pageindex as _pi
        _config_path = Path(_pi.__file__).parent / "config.yaml"
        self._model: str = model or _load_default_model(_config_path) or "gpt-4o"

        self._db = CorpusDB(db_path)

        if client is not None:
            self._client = client
        else:
            self._client = PageIndexClient(
                api_key=api_key,
                model=self._model,
                workspace=workspace,
            )

        # Lock serialises _meta.json writes when index_folder uses threads
        self._meta_lock = threading.Lock()
        # In-memory cache for the topic tree; invalidated by build_topic_tree()
        self._tree_cache: Optional[list] = None

    # ------------------------------------------------------------------
    # Folder / document indexing
    # ------------------------------------------------------------------

    def index_folder(
        self,
        folder_path: str | Path,
        recursive: bool = True,
        max_workers: int = 4,
    ) -> list[str]:
        """
        Walk *folder_path*, index all PDF files found, and return a list of
        all doc_ids (both newly indexed and previously cached via hash skip).

        Parameters
        ----------
        folder_path : Root folder to scan.
        recursive   : If True, uses rglob('*.pdf'); otherwise glob('*.pdf').
        max_workers : Number of concurrent indexing threads.
        """
        folder = Path(folder_path).expanduser().resolve()
        if not folder.is_dir():
            raise NotADirectoryError(f"Not a directory: {folder}")

        paths = list(folder.rglob("*.pdf") if recursive else folder.glob("*.pdf"))
        if not paths:
            print(f"No PDF files found in {folder}")
            return []

        print(f"Found {len(paths)} PDF file(s) in {folder}. Indexing...")
        doc_ids: list[str] = []

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(self.index_document, p): p for p in paths}
            for future in as_completed(futures):
                path = futures[future]
                try:
                    doc_id = future.result()
                    doc_ids.append(doc_id)
                except Exception as exc:
                    print(f"Error indexing {path.name}: {exc}")

        return doc_ids

    def index_document(self, file_path: str | Path) -> str:
        """
        Index a single PDF (or Markdown) file.

        Returns the doc_id string — always, whether the file was newly indexed
        or skipped because it was already up-to-date (same SHA-256 hash).

        On change detection (hash differs), the old workspace entry is cleaned
        up before re-indexing.
        """
        file_path = str(Path(file_path).expanduser().resolve())
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")

        new_hash = _file_hash(file_path)
        existing = self._db.get_document_by_path(file_path)

        if existing and existing["file_hash"] == new_hash:
            # Already indexed and unchanged — return existing doc_id
            return existing["doc_id"]

        if existing:
            # File has changed — clean up old workspace entry first
            self._delete_workspace_doc(existing["doc_id"])
            self._db.delete_document(existing["doc_id"])

        # Index the document (lock prevents concurrent _meta.json corruption)
        with self._meta_lock:
            doc_id = self._client.index(file_path)

        # Read back lightweight metadata (structure/pages have been popped by client)
        doc_meta = self._client.documents[doc_id]
        file_type = doc_meta.get("type", "pdf")
        page_count = doc_meta.get("page_count")  # None for Markdown

        self._db.upsert_document(
            doc_id=doc_id,
            file_path=file_path,
            file_hash=new_hash,
            doc_name=doc_meta.get("doc_name", Path(file_path).stem),
            file_type=file_type,
            page_count=page_count,
            doc_description=doc_meta.get("doc_description"),
        )

        return doc_id

    # ------------------------------------------------------------------
    # Workspace orphan cleanup (no PageIndexClient.delete() exists)
    # ------------------------------------------------------------------

    def _delete_workspace_doc(self, doc_id: str) -> None:
        """
        Remove a document's workspace files when it is re-indexed.
        Handles:
          - {workspace}/{doc_id}.json  (structure file)
          - {workspace}/_meta.json     (metadata index)
          - self._client.documents     (in-memory dict)
        """
        workspace = self._client.workspace
        if workspace is None:
            return

        # Remove structure JSON
        doc_json = workspace / f"{doc_id}.json"
        if doc_json.exists():
            try:
                doc_json.unlink()
            except OSError as exc:
                print(f"Warning: could not remove {doc_json.name}: {exc}")

        # Patch _meta.json
        meta_path = workspace / "_meta.json"
        if meta_path.exists():
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                if doc_id in meta:
                    del meta[doc_id]
                    with open(meta_path, "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=2)
            except (OSError, json.JSONDecodeError) as exc:
                print(f"Warning: could not update _meta.json: {exc}")

        # Pop from in-memory client dict
        self._client.documents.pop(doc_id, None)

    # ------------------------------------------------------------------
    # Topic tree
    # ------------------------------------------------------------------

    def build_topic_tree(self) -> list[dict]:
        """
        Build (or rebuild) the topic → subtopic classification tree for all
        indexed documents using LLM-powered two-phase clustering.

        Phase 1 (LLM)          : Generate taxonomy titles + descriptions.
        Phase 2 (deterministic) : Classify each document concurrently.

        The DB write is atomic: on any failure the previous tree is preserved.

        Returns the new topic tree (same format as get_topic_tree()).
        """
        docs = self._db.get_all_documents()
        if not docs:
            raise ValueError("No documents are indexed. Call index_folder() first.")

        cluster_inputs = [
            {
                "doc_id": d["doc_id"],
                "doc_name": d["doc_name"],
                "doc_description": d.get("doc_description") or "",
            }
            for d in docs
        ]

        # Phase 1 + 2
        all_nodes, doc_assignments = _tree_module.build_topic_tree(
            cluster_inputs, self._model
        )

        # Validate before any destructive DB operation
        if not all_nodes:
            raise ValueError(
                "LLM returned an empty taxonomy. build_topic_tree() aborted; "
                "the existing topic tree has been preserved."
            )

        indexed_doc_ids = {d["doc_id"] for d in docs}
        assigned_doc_ids = set(doc_assignments.keys())
        missing = indexed_doc_ids - assigned_doc_ids
        if missing:
            raise ValueError(
                f"Classification incomplete: {len(missing)} document(s) were not assigned "
                f"to any subtopic. build_topic_tree() aborted. Missing: {missing}"
            )

        # Atomic DB write
        self._db.replace_topic_tree(all_nodes, doc_assignments)

        # Invalidate cache
        self._tree_cache = None

        return self.get_topic_tree()

    def get_topic_tree(self) -> list[dict]:
        """
        Return the topic tree, loading from the DB and caching in memory.

        Tree format:
        [
          {
            "node_id": str, "title": str, "description": str|None,
            "subtopics": [
              {
                "node_id": str, "title": str, "description": str|None,
                "documents": [
                  {"doc_id": str, "doc_name": str, "doc_description": str|None,
                   "file_type": str, "page_count": int|None}
                ]
              }
            ]
          }
        ]
        """
        if self._tree_cache is None:
            self._tree_cache = self._db.get_topic_tree()
        return self._tree_cache

    # ------------------------------------------------------------------
    # Document queries
    # ------------------------------------------------------------------

    def list_documents(
        self,
        topic: Optional[str] = None,
        subtopic: Optional[str] = None,
        doc_name: Optional[str] = None,
        since: Optional[datetime] = None,
    ) -> list[dict]:
        """
        Return documents filtered by topic title, subtopic title, partial doc
        name or index date.

        All parameters are optional and combinable. Returns all documents when
        called with no arguments.

        Parameters
        ----------
        topic    : Exact topic title string (level-1 node).
        subtopic : Exact subtopic title string (level-2 node).
                   When combined with *topic*, lookup is scoped under that topic.
        doc_name : Partial document name (SQL LIKE match, case-insensitive).
        since    : Only return documents indexed on or after this datetime.
        """
        return self._db.list_documents(
            topic_title=topic,
            subtopic_title=subtopic,
            doc_name_like=doc_name,
            since=since,
        )

    # ------------------------------------------------------------------
    # Retrieval delegation → PageIndexClient
    # ------------------------------------------------------------------

    def get_document_structure(self, doc_id: str) -> dict:
        """Return the section/node tree for a document (lazy-loaded from workspace)."""
        return self._client.get_document_structure(doc_id)

    def get_page_content(self, doc_id: str, pages: str) -> str:
        """
        Return raw text for the given page range.
        *pages* accepts "5", "5-7", or "3,8" formats.
        """
        return self._client.get_page_content(doc_id, pages)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False
