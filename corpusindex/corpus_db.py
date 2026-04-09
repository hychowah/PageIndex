"""
corpus_db.py — SQLite persistence layer for CorpusIndex.

Two tables:
  corpus_nodes  — self-referential adjacency list for topic/subtopic tree (N levels)
  documents     — per-document metadata with FK to corpus_nodes for subtopic assignment
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional


class CorpusDB:
    def __init__(self, db_path: str):
        self._db_path = str(Path(db_path).expanduser().resolve())
        # check_same_thread=False is safe here because CorpusIndex serialises
        # all writes through _meta_lock; reads are naturally thread-safe in SQLite.
        self.conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # Enable WAL for better concurrent read performance
        self.conn.execute("PRAGMA journal_mode=WAL")
        # Enforce foreign key constraints
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._create_tables()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    def _create_tables(self):
        with self.conn:
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS corpus_nodes (
                    node_id    TEXT PRIMARY KEY,
                    parent_id  TEXT REFERENCES corpus_nodes(node_id) ON DELETE CASCADE,
                    level      INTEGER NOT NULL,
                    title      TEXT NOT NULL,
                    description TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS documents (
                    doc_id        TEXT PRIMARY KEY,
                    file_path     TEXT NOT NULL UNIQUE,
                    file_hash     TEXT NOT NULL,
                    doc_name      TEXT NOT NULL,
                    file_type     TEXT NOT NULL,
                    page_count    INTEGER,
                    doc_description TEXT,
                    subtopic_id   TEXT REFERENCES corpus_nodes(node_id) ON DELETE SET NULL,
                    indexed_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_doc_subtopic
                    ON documents(subtopic_id);
            """)

    # ------------------------------------------------------------------
    # Document CRUD
    # ------------------------------------------------------------------

    def get_document_by_path(self, file_path: str) -> Optional[dict]:
        cur = self.conn.execute(
            "SELECT * FROM documents WHERE file_path = ?",
            (str(file_path),)
        )
        row = cur.fetchone()
        return dict(row) if row else None

    def get_document_by_id(self, doc_id: str) -> Optional[dict]:
        cur = self.conn.execute(
            "SELECT * FROM documents WHERE doc_id = ?",
            (doc_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None

    def upsert_document(
        self,
        doc_id: str,
        file_path: str,
        file_hash: str,
        doc_name: str,
        file_type: str,
        page_count: Optional[int],
        doc_description: Optional[str],
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO documents
                    (doc_id, file_path, file_hash, doc_name, file_type,
                     page_count, doc_description, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(doc_id) DO UPDATE SET
                    file_path       = excluded.file_path,
                    file_hash       = excluded.file_hash,
                    doc_name        = excluded.doc_name,
                    file_type       = excluded.file_type,
                    page_count      = excluded.page_count,
                    doc_description = excluded.doc_description,
                    indexed_at      = excluded.indexed_at
                """,
                (doc_id, str(file_path), file_hash, doc_name,
                 file_type, page_count, doc_description),
            )

    def delete_document(self, doc_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))

    def get_all_documents(self) -> list[dict]:
        cur = self.conn.execute("SELECT * FROM documents")
        return [dict(row) for row in cur.fetchall()]

    # ------------------------------------------------------------------
    # Filtered document listing
    # ------------------------------------------------------------------

    def list_documents(
        self,
        topic_title: Optional[str] = None,
        subtopic_title: Optional[str] = None,
        doc_name_like: Optional[str] = None,
        since: Optional[datetime] = None,
    ) -> list[dict]:
        """
        Filter documents by topic/subtopic title (exact match), doc name (LIKE),
        and/or indexed_at >= since.

        For subtopic_title, the lookup is scoped under the matched topic when
        topic_title is also provided — avoiding ambiguity across topics with
        identically named subtopics.
        """
        # Resolve topic → node_id
        topic_id: Optional[str] = None
        if topic_title:
            cur = self.conn.execute(
                "SELECT node_id FROM corpus_nodes WHERE level = 1 AND title = ?",
                (topic_title,)
            )
            row = cur.fetchone()
            if not row:
                return []
            topic_id = row["node_id"]

        # Resolve subtopic → node_id (scoped under topic when topic_id is known)
        subtopic_id: Optional[str] = None
        if subtopic_title:
            if topic_id:
                cur = self.conn.execute(
                    "SELECT node_id FROM corpus_nodes WHERE level = 2 AND title = ? AND parent_id = ?",
                    (subtopic_title, topic_id)
                )
            else:
                cur = self.conn.execute(
                    "SELECT node_id FROM corpus_nodes WHERE level = 2 AND title = ?",
                    (subtopic_title,)
                )
            row = cur.fetchone()
            if not row:
                return []
            subtopic_id = row["node_id"]

        # Build query
        clauses = []
        params: list = []

        if subtopic_id:
            clauses.append("d.subtopic_id = ?")
            params.append(subtopic_id)
        elif topic_id:
            # All docs under any subtopic of this topic
            clauses.append(
                "d.subtopic_id IN "
                "(SELECT node_id FROM corpus_nodes WHERE parent_id = ?)"
            )
            params.append(topic_id)

        if doc_name_like:
            clauses.append("d.doc_name LIKE ?")
            params.append(f"%{doc_name_like}%")

        if since:
            clauses.append("d.indexed_at >= ?")
            params.append(since.isoformat() if isinstance(since, datetime) else str(since))

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT d.*, n1.title AS subtopic_title, n2.title AS topic_title
            FROM documents d
            LEFT JOIN corpus_nodes n1 ON n1.node_id = d.subtopic_id
            LEFT JOIN corpus_nodes n2 ON n2.node_id = n1.parent_id
            {where}
            ORDER BY d.indexed_at DESC
        """
        cur = self.conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    # ------------------------------------------------------------------
    # Atomic topic tree replacement
    # ------------------------------------------------------------------

    def replace_topic_tree(
        self,
        nodes: list[dict],
        doc_assignments: dict[str, str],
    ) -> None:
        """
        Atomically replace the entire topic tree and all document subtopic
        assignments in a single transaction.

        nodes: [{"node_id": str, "parent_id": str|None, "level": int,
                 "title": str, "description": str|None}]
        doc_assignments: {doc_id: subtopic_node_id}
        """
        with self.conn:
            # 1. Wipe existing tree; ON DELETE CASCADE clears child nodes.
            #    Root nodes have parent_id = NULL so delete them explicitly.
            self.conn.execute(
                "DELETE FROM corpus_nodes WHERE parent_id IS NULL"
            )
            # 2. NULL out all subtopic assignments
            self.conn.execute("UPDATE documents SET subtopic_id = NULL")

            # 3. Insert new nodes — topics first (level 1), then subtopics (level 2)
            #    so FK constraints are satisfied.
            sorted_nodes = sorted(nodes, key=lambda n: n["level"])
            for node in sorted_nodes:
                self.conn.execute(
                    """
                    INSERT INTO corpus_nodes (node_id, parent_id, level, title, description)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        node["node_id"],
                        node.get("parent_id"),
                        node["level"],
                        node["title"],
                        node.get("description"),
                    ),
                )

            # 4. Assign subtopic_ids to documents
            for doc_id, subtopic_id in doc_assignments.items():
                self.conn.execute(
                    "UPDATE documents SET subtopic_id = ? WHERE doc_id = ?",
                    (subtopic_id, doc_id),
                )

    # ------------------------------------------------------------------
    # Topic tree retrieval
    # ------------------------------------------------------------------

    def get_topic_tree(self) -> list[dict]:
        """
        Load the full topic tree from the adjacency list and return a nested
        list of topic dicts:

        [
          {
            "node_id": str,
            "title": str,
            "description": str|None,
            "subtopics": [
              {
                "node_id": str,
                "title": str,
                "description": str|None,
                "documents": [
                  {"doc_id": str, "doc_name": str, "doc_description": str|None,
                   "file_type": str, "page_count": int|None}
                ]
              }
            ]
          }
        ]
        """
        node_rows = self.conn.execute("SELECT * FROM corpus_nodes").fetchall()
        doc_rows = self.conn.execute(
            "SELECT doc_id, doc_name, doc_description, file_type, page_count, subtopic_id "
            "FROM documents"
        ).fetchall()
        return _build_tree_from_rows(
            [dict(r) for r in node_rows],
            [dict(r) for r in doc_rows],
        )

    # ------------------------------------------------------------------
    # Context manager / lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


# ------------------------------------------------------------------
# Pure helper — tree assembly from flat rows
# ------------------------------------------------------------------

def _build_tree_from_rows(
    node_rows: list[dict],
    doc_rows: list[dict],
) -> list[dict]:
    """
    Build a nested topic-tree from flat adjacency-list rows.
    Single-pass O(N+D) where N = nodes, D = documents.
    """
    # Index nodes by node_id
    node_by_id: dict[str, dict] = {}
    for row in node_rows:
        node_by_id[row["node_id"]] = {
            "node_id": row["node_id"],
            "title": row["title"],
            "description": row.get("description"),
        }

    # Attach documents to their subtopic node
    for doc in doc_rows:
        sid = doc.get("subtopic_id")
        if sid and sid in node_by_id:
            node_by_id[sid].setdefault("documents", []).append({
                "doc_id": doc["doc_id"],
                "doc_name": doc["doc_name"],
                "doc_description": doc.get("doc_description"),
                "file_type": doc.get("file_type"),
                "page_count": doc.get("page_count"),
            })

    # Build parent→children map
    children_of: dict[str, list] = {}
    roots: list[dict] = []
    for row in node_rows:
        parent = row.get("parent_id")
        if parent:
            children_of.setdefault(parent, []).append(node_by_id[row["node_id"]])
        else:
            roots.append(node_by_id[row["node_id"]])

    # Attach subtopics to topics
    for topic in roots:
        subs = children_of.get(topic["node_id"], [])
        # Ensure "documents" key exists on each subtopic
        for sub in subs:
            sub.setdefault("documents", [])
        topic["subtopics"] = subs

    return roots
