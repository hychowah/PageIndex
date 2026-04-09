# PageIndex + CorpusIndex

You are a coding assistant working on this codebase. Start here.

## What This Is
A fork of [VectifyAI/PageIndex](https://github.com/VectifyAI/PageIndex) — an LLM-powered document indexer that builds hierarchical tree structures from PDFs/Markdown for vectorless RAG. This fork adds `corpusindex/`, a multi-document layer on top that indexes entire folders, persists metadata in SQLite, and clusters documents into a topic/subtopic taxonomy.

## Navigate the Docs
Read [docs/INDEX.md](docs/INDEX.md) to find the right doc for your task.
Do NOT read all docs upfront — each is focused and self-contained.

## Essential Facts
- **Language / runtime**: Python 3.11+
- **Entry point (single doc)**: `run_pageindex.py`
- **Entry point (multi-doc)**: `corpusindex/corpus.py` — `CorpusIndex` class
- **Install**: `pip install -r requirements.txt`
- **Run (CLI)**: `python run_pageindex.py --pdf_path /path/to/doc.pdf`
- **Run (library)**: `from corpusindex import CorpusIndex`
- **Test**: No test suite — see [docs/setup.md](docs/setup.md) for manual validation
- **Key config**: `pageindex/config.yaml` (model, TOC window, node thresholds)
- **API key**: set `OPENAI_API_KEY` in `.env` (or `CHATGPT_API_KEY` as alias)

## Two Packages
| Package | What it is |
|---|---|
| `pageindex/` | Upstream fork — single-document indexing pipeline. Do not modify without good reason. |
| `corpusindex/` | Your addition — folder-level indexing, SQLite metadata, topic tree. Modify freely. |
