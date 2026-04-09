"""
corpus_tree.py — LLM-backed topic/subtopic taxonomy builder for CorpusIndex.

Two-phase approach:
  Phase 1 (LLM)           : Generate taxonomy titles + descriptions only.
                            No doc_ids flow through the LLM — eliminates
                            UUID hallucination / corruption risk entirely.
  Phase 2 (deterministic) : Classify each document against the taxonomy via
                            independent LLM calls run concurrently.
                            Every doc_id is guaranteed an assignment.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional

from pageindex.utils import llm_completion


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def build_topic_tree(
    documents: list[dict],
    model: str,
    llm_fn: Callable = llm_completion,
) -> tuple[list[dict], dict[str, str]]:
    """
    Cluster *documents* into a 2-level topic → subtopic taxonomy.

    Parameters
    ----------
    documents : list of {doc_id, doc_name, doc_description}
    model     : LiteLLM model string
    llm_fn    : injectable LLM callable — signature llm_fn(model, prompt) -> str
                Defaults to pageindex.utils.llm_completion.

    Returns
    -------
    (taxonomy, doc_assignments)
    taxonomy        : [{"node_id": str, "parent_id": str|None, "level": int,
                        "title": str, "description": str}]
                      Flat list ready for CorpusDB.replace_topic_tree().
    doc_assignments : {doc_id: subtopic_node_id}
    """
    if not documents:
        return [], {}

    # ------------------------------------------------------------------
    # Phase 1 — build taxonomy (titles + descriptions only, no doc_ids)
    # ------------------------------------------------------------------
    taxonomy_raw = _generate_taxonomy(documents, model, llm_fn)

    # ------------------------------------------------------------------
    # Phase 2 — classify each document against the taxonomy
    # ------------------------------------------------------------------
    # Build a flat subtopic list with stable numeric keys for classification
    subtopics_flat: list[dict] = []
    index_to_ids: dict[int, tuple[str, str]] = {}  # index -> (topic_node_id, subtopic_node_id)

    import uuid as _uuid
    # Assign stable node_ids now so Phase 2 can reference them by index
    topic_nodes: list[dict] = []
    subtopic_nodes: list[dict] = []

    for topic in taxonomy_raw:
        topic_node_id = str(_uuid.uuid4())
        topic_nodes.append({
            "node_id": topic_node_id,
            "parent_id": None,
            "level": 1,
            "title": topic["title"],
            "description": topic.get("description", ""),
        })
        for sub in topic.get("subtopics", []):
            sub_node_id = str(_uuid.uuid4())
            idx = len(subtopics_flat)
            subtopics_flat.append({
                "index": idx,
                "topic_title": topic["title"],
                "title": sub["title"],
                "description": sub.get("description", ""),
            })
            index_to_ids[idx] = (topic_node_id, sub_node_id)
            subtopic_nodes.append({
                "node_id": sub_node_id,
                "parent_id": topic_node_id,
                "level": 2,
                "title": sub["title"],
                "description": sub.get("description", ""),
            })

    all_nodes = topic_nodes + subtopic_nodes

    # Classify all documents concurrently
    doc_assignments: dict[str, str] = _classify_documents(
        documents, subtopics_flat, index_to_ids, model, llm_fn
    )

    return all_nodes, doc_assignments


# ---------------------------------------------------------------------------
# Phase 1 helpers — taxonomy generation
# ---------------------------------------------------------------------------

def _generate_taxonomy(
    documents: list[dict],
    model: str,
    llm_fn: Callable,
    batch_size: int = 20,
) -> list[dict]:
    """
    Generate a topic/subtopic taxonomy from document names + descriptions.
    Uses a single LLM call for ≤ batch_size docs; batch + merge for larger sets.
    """
    if len(documents) <= batch_size:
        prompt = _taxonomy_prompt(documents)
        response = llm_fn(model, prompt)
        return _parse_taxonomy(response)

    # Batch path: generate partial taxonomies, then merge
    batches = [documents[i:i + batch_size] for i in range(0, len(documents), batch_size)]
    partial_taxonomies: list[list[dict]] = []
    for batch in batches:
        prompt = _taxonomy_prompt(batch)
        response = llm_fn(model, prompt)
        partial_taxonomies.append(_parse_taxonomy(response))

    merge_prompt = _merge_taxonomy_prompt(partial_taxonomies)
    merged_response = llm_fn(model, merge_prompt)
    return _parse_taxonomy(merged_response)


def _taxonomy_prompt(documents: list[dict]) -> str:
    doc_list = "\n".join(
        f"- {doc['doc_name']}: {doc.get('doc_description', 'No description available.')}"
        for doc in documents
    )
    return f"""You are a document librarian. Analyse the following documents and organise them into a clear 2-level taxonomy: topics and subtopics.

Documents:
{doc_list}

Rules:
1. Create 2–8 top-level topics that broadly categorise the content.
2. Each topic must have 1–6 subtopics that further refine the category.
3. Output ONLY valid JSON — no prose, no markdown fences.
4. Do NOT include document names or IDs in the output.
5. Every topic and subtopic must have a short, descriptive title and a one-sentence description.

Required JSON format:
[
  {{
    "title": "Topic Title",
    "description": "One sentence describing this topic.",
    "subtopics": [
      {{
        "title": "Subtopic Title",
        "description": "One sentence describing this subtopic."
      }}
    ]
  }}
]"""


def _merge_taxonomy_prompt(partial_taxonomies: list[list[dict]]) -> str:
    serialised = json.dumps(partial_taxonomies, indent=2)
    return f"""You are a document librarian. You have received multiple partial topic taxonomies from different document batches. Merge them into a single coherent 2-level taxonomy, consolidating overlapping topics and subtopics.

Partial taxonomies:
{serialised}

Rules:
1. Merge similar topics and subtopics with consistent naming.
2. Keep the total to 2–10 topics, each with 1–6 subtopics.
3. Output ONLY valid JSON — no prose, no markdown fences.
4. Do NOT include document names or IDs in the output.
5. Every topic and subtopic must have a short title and a one-sentence description.

Required JSON format:
[
  {{
    "title": "Topic Title",
    "description": "One sentence describing this topic.",
    "subtopics": [
      {{
        "title": "Subtopic Title",
        "description": "One sentence describing this subtopic."
      }}
    ]
  }}
]"""


def _parse_taxonomy(response: str) -> list[dict]:
    """
    Parse an LLM response into a list of topic dicts.
    Strips markdown code fences if present. Raises ValueError on failure.
    """
    text = response.strip()
    # Strip ```json ... ``` or ``` ... ``` fences
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Failed to parse taxonomy JSON from LLM response: {exc}\n"
            f"Response was:\n{response[:500]}"
        ) from exc

    if not isinstance(parsed, list) or not parsed:
        raise ValueError(
            f"Taxonomy must be a non-empty JSON array, got: {type(parsed)}"
        )

    for item in parsed:
        if "title" not in item or "subtopics" not in item:
            raise ValueError(f"Taxonomy topic missing 'title' or 'subtopics': {item}")
        for sub in item.get("subtopics", []):
            if "title" not in sub:
                raise ValueError(f"Subtopic missing 'title': {sub}")

    return parsed


# ---------------------------------------------------------------------------
# Phase 2 helpers — document classification
# ---------------------------------------------------------------------------

def _classify_documents(
    documents: list[dict],
    subtopics_flat: list[dict],
    index_to_ids: dict[int, tuple[str, str]],
    model: str,
    llm_fn: Callable,
    max_workers: int = 8,
) -> dict[str, str]:
    """
    Classify each document into exactly one subtopic.
    Returns {doc_id: subtopic_node_id}.
    All docs are guaranteed an assignment (fallback to index 0 on any error).
    """
    fallback_subtopic_id = index_to_ids[0][1] if index_to_ids else None

    def classify_one(doc: dict) -> tuple[str, str]:
        prompt = _classify_prompt(doc, subtopics_flat)
        response = llm_fn(model, prompt)
        idx = _parse_classification(response, len(subtopics_flat))
        _, subtopic_node_id = index_to_ids.get(idx, index_to_ids.get(0, (None, fallback_subtopic_id)))
        return doc["doc_id"], subtopic_node_id

    results: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(classify_one, doc): doc for doc in documents}
        for future in as_completed(futures):
            doc = futures[future]
            try:
                doc_id, subtopic_id = future.result()
                results[doc_id] = subtopic_id
            except Exception as exc:
                # Fallback: assign to first subtopic rather than silently drop
                print(f"Warning: classification failed for '{doc.get('doc_name')}': {exc}. "
                      f"Assigning to first subtopic.")
                results[doc["doc_id"]] = fallback_subtopic_id

    return results


def _classify_prompt(doc: dict, subtopics_flat: list[dict]) -> str:
    subtopic_list = "\n".join(
        f"{s['index']}: [{s['topic_title']} / {s['title']}] — {s.get('description', '')}"
        for s in subtopics_flat
    )
    return f"""You are a document classifier. Choose the single most appropriate subtopic for the document below.

Document name: {doc['doc_name']}
Document description: {doc.get('doc_description', 'No description available.')}

Available subtopics (format: index: [Topic / Subtopic] — description):
{subtopic_list}

Output ONLY the integer index of the best matching subtopic. No explanation, no punctuation, just the number."""


def _parse_classification(response: str, num_subtopics: int) -> int:
    """Extract an integer index from the LLM classification response."""
    text = response.strip()
    # Try to extract the first integer found
    match = re.search(r"\d+", text)
    if match:
        idx = int(match.group())
        if 0 <= idx < num_subtopics:
            return idx
    # Fallback to 0
    return 0
