# Setup

## Prerequisites

- Python 3.11+
- An LLM API key (OpenAI, Anthropic, xAI, or any LiteLLM-supported provider)

---

## Installation

```bash
# 1. Clone the repo (or your fork)
git clone https://github.com/VectifyAI/PageIndex.git
cd PageIndex

# 2. Create and activate a virtual environment
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt
```

---

## Environment Variables

Create a `.env` file in the repo root (it is gitignored):

```env
OPENAI_API_KEY=sk-...          # Required — used by LiteLLM for all LLM calls
# CHATGPT_API_KEY=sk-...       # Accepted as alias if OPENAI_API_KEY is not set
```

For non-OpenAI providers (xAI, Anthropic, etc.), set their respective key:
```env
XAI_API_KEY=xai-...
ANTHROPIC_API_KEY=sk-ant-...
```

Then update `pageindex/config.yaml` to use the matching model string:
```yaml
model: "anthropic/claude-sonnet-4-6"
```

---

## Configuration

`pageindex/config.yaml` — edit before running:

| Key | Default | Effect |
|---|---|---|
| `model` | `"xai/grok-4-1-fast-non-reasoning"` | LLM used for indexing |
| `retrieve_model` | same as `model` | LLM used for retrieval agent |
| `toc_check_page_num` | `20` | How many pages to scan for a TOC |
| `max_page_num_each_node` | `10` | Max pages before a node is recursively split |
| `max_token_num_each_node` | `20000` | Max tokens before a node is recursively split |
| `if_add_node_id` | `"yes"` | Add `node_id` field to each node |
| `if_add_node_summary` | `"yes"` | Generate LLM summary per node |
| `if_add_doc_description` | `"no"` | Generate a top-level document description |
| `if_add_node_text` | `"no"` | Store raw page text on each node |

---

## Running — Single Document (CLI)

```bash
# Index a PDF — output written to ./results/<name>_structure.json
python run_pageindex.py --pdf_path /path/to/document.pdf

# Index a Markdown file
python run_pageindex.py --md_path /path/to/document.md

# Override model and options
python run_pageindex.py --pdf_path doc.pdf \
  --model gpt-4o-2024-11-20 \
  --toc-check-pages 15 \
  --max-pages-per-node 8 \
  --if-add-doc-description yes
```

---

## Running — Folder Indexing (Library)

```python
from corpusindex import CorpusIndex

corpus = CorpusIndex(
    db_path="corpus.db",           # SQLite file (created if absent)
    workspace="corpus_workspace",  # PageIndexClient workspace dir
    model="gpt-4o-2024-11-20",    # optional; reads config.yaml default if omitted
)

# Index all PDFs in a folder (incremental — skips unchanged files)
doc_ids = corpus.index_folder("PDF/", recursive=True, max_workers=4)

# Build topic tree (LLM clustering — call after indexing)
tree = corpus.build_topic_tree()

# Query
docs = corpus.list_documents(topic="Safety Standards")
struct = corpus.get_document_structure(doc_ids[0])
text = corpus.get_page_content(doc_ids[0], "1-3")

corpus.close()
```

---

## Manual Validation (No Test Suite)

```bash
# 1. Run CLI on sample PDF
python run_pageindex.py --pdf_path "PDF/Robot/Overview of Explosion.pdf"
# Expected: results/Overview of Explosion_structure.json created

# 2. Check SQLite after folder index
python -c "
from corpusindex import CorpusIndex
c = CorpusIndex()
c.index_folder('PDF/', recursive=True)
print(c.list_documents())
c.close()
"

# 3. Inspect DB directly
sqlite3 corpus.db ".tables"
sqlite3 corpus.db "SELECT doc_name, file_type, indexed_at FROM documents"
sqlite3 corpus.db "SELECT title, level FROM corpus_nodes"

# 4. Verify incremental skip (re-run same folder → no LLM calls, same doc_ids)
```

---

## Common Failures

| Symptom | Cause | Fix |
|---|---|---|
| `AuthenticationError` from LiteLLM | Missing or wrong API key | Check `.env` has `OPENAI_API_KEY` set correctly |
| `ValueError: Unknown config key` | Custom key added to `config.yaml` | `ConfigLoader` rejects unknown keys — add corpusindex config elsewhere |
| `FileNotFoundError: config.yaml` | Running from unexpected cwd | `CorpusIndex` resolves config via `Path(__file__).parent / "config.yaml"` — this is automatic |
| `corpus.db` locked | Two `CorpusIndex` instances open on same db | Use `with CorpusIndex(...) as corpus:` or call `corpus.close()` explicitly |
| `PageIndexClient` re-indexes every run | SHA-256 hash not matching | Ensure `db_path` and `workspace` point to the same paths across runs (use absolute paths) |
| LLM returns non-JSON in `build_topic_tree` | Model not following JSON-only instruction | Retry; or switch to a model with stronger instruction following (e.g., `gpt-4o`) |
