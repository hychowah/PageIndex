# Changelog

Significant changes to this codebase. Maintained via `/changelog-updater`.

## [Unreleased]
<!-- Use /changelog-updater in chat to add entries here -->

---

## 2026

- [2026-04-09] feat: add `corpusindex` multi-document folder indexing layer on top of `pageindex` fork
  - New package `corpusindex/` with `CorpusIndex`, `CorpusDB`, `build_topic_tree`
  - SQLite persistence with adjacency-list topic tree schema
  - Two-phase LLM clustering (taxonomy generation + per-doc classification)
  - SHA-256 incremental change detection (skips unchanged files on re-index)
  - Concurrent indexing via `ThreadPoolExecutor`
  - Atomic topic tree replacement in single SQLite transaction
  - Branch: `feature/multi-doc-layer`

---

## Entry Format
`- [YYYY-MM-DD] <type>: <description>`

Types: `feat` | `fix` | `refactor` | `breaking` | `docs`
