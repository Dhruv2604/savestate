"""
Document Processing & RAG Embedding Pipeline Example.

Demonstrates checkpointing expensive OCR extraction and embedding generation
so failures during vector upsert never re-embed already-processed chunks.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))

from savestate import SaveState, current_idempotency_key, durable_step


def build_document_pipeline(client: SaveState):
    @durable_step(name="extract_document", client=client)
    def extract_document(file_path: str) -> dict[str, Any]:
        return {"file": file_path, "text": f"Extracted contents of {file_path}", "pages": 12}

    @durable_step(name="generate_embeddings", client=client, is_llm_step=True, estimated_cost_usd=0.04, llm_tokens=14000)
    def generate_embeddings(doc: dict[str, Any]) -> dict[str, Any]:
        # Expensive embedding call — cached after first success
        return {"chunks": 24, "dims": 1536, "file": doc["file"]}

    @durable_step(name="upsert_vector_db", client=client, max_retries=3)
    def upsert_vector_db(embeddings: dict[str, Any]) -> dict[str, Any]:
        # Pass deterministic idempotency key as upsert batch ID / namespace marker
        return {"upserted": embeddings["chunks"], "batch_id": current_idempotency_key()}

    def process_document(file_path: str, execution_id: str) -> dict[str, Any]:
        with client.workflow("document-rag-pipeline", execution_id=execution_id, version="v1"):
            doc = extract_document(file_path)
            emb = generate_embeddings(doc)
            return upsert_vector_db(emb)

    return process_document


if __name__ == "__main__":
    ss = SaveState(local_db_path=str(Path(__file__).resolve().parent / "doc_rag.db"))
    run = build_document_pipeline(ss)
    print(run("contracts/q4_msa.pdf", execution_id="exec_doc_001"))
