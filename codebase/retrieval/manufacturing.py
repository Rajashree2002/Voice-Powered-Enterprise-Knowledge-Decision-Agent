"""The curated manufacturing knowledge base and its independent Qdrant index."""
import csv
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from configs.settings import get_settings
from ingestion.idp_pipeline import Chunk
from retrieval.vector_store import VectorStore

INPUT = Path(__file__).resolve().parents[1] / "input"


def knowledge_chunks():
    references = json.loads((INPUT / "Manufacturing/references.json").read_text(encoding="utf-8"))
    for ref in references:
        chunk_id = str(uuid5(NAMESPACE_URL, ref["url"] + "#" + ref["title"]))
        yield Chunk(chunk_id=chunk_id, doc_id=chunk_id, content=f"{ref['title']}\n{ref['content']}",
                    section_title=ref["title"], source_file=ref["source"], source_url=ref["url"],
                    repository="Manufacturing", department="Manufacturing", doc_type="Guide",
                    doc_origin="EXTERNAL", chunk_keywords=ref["keywords"])
    plant = INPUT / "Plant"
    for document in sorted(plant.glob("*.txt")):
        chunk_id = str(uuid5(NAMESPACE_URL, "manufacturing-demo/" + document.name))
        yield Chunk(chunk_id=chunk_id, doc_id=chunk_id, content=document.read_text(encoding="utf-8"),
                    section_title=document.stem, source_file=document.with_suffix(".pdf").name,
                    page_number=1, repository="Plant", department="Plant", doc_type="Guide", access_roles=["PLANT"])
    with (plant / "maintenance-tickets.csv").open(encoding="utf-8", newline="") as ticket_file:
        for ticket in csv.DictReader(ticket_file):
            identifier = ticket["id"]
            chunk_id = str(uuid5(NAMESPACE_URL, "manufacturing-demo/" + identifier))
            yield Chunk(chunk_id=chunk_id, doc_id=chunk_id, ticket_id=identifier,
                        content=f"{identifier} {ticket['subject']}\n{ticket['description']}\n{ticket['resolution']}",
                        section_title=ticket["subject"], source_file=identifier, category="Plant",
                        repository="Plant", department="Plant", doc_type="Ticket", access_roles=["PLANT"])


def build_manufacturing_store():
    settings = get_settings()
    if settings.manufacturing_collection == settings.qdrant_collection:
        raise ValueError("The manufacturing collection must differ from the workspace collection.")
    store = VectorStore(collection_name=settings.manufacturing_collection)
    if not settings.manufacturing_seed_bundled:
        return store
    chunks = list(knowledge_chunks())
    indexed = store.client.retrieve(collection_name=store.COLLECTION,
                                    ids=[chunk.chunk_id for chunk in chunks], with_payload=True)
    existing = {str(point.id): point.payload or {} for point in indexed}
    changed = [chunk for chunk in chunks if any(
        existing.get(chunk.chunk_id, {}).get(field) != getattr(chunk, field)
        for field in ("content", "source_file", "source_url", "chunk_keywords")
    )]
    store.upsert_chunks(changed)
    return store


def find_manufacturing_sources(store, reranker, query, *, include_plant):
    repositories = ["Manufacturing", "Plant"] if include_plant else ["Manufacturing"]
    hits = store.search(query, top_k=8, filters={"repository": repositories})
    if not hits:
        return []
    raw_scores = reranker.predict([[query, hit["payload"]["content"][:1500]] for hit in hits],
                                 show_progress_bar=False)
    scores = 1 / (1 + np.exp(-np.clip(raw_scores, -80, 80)))
    ranked = sorted(zip(scores, hits), key=lambda pair: pair[0], reverse=True)
    return [(float(score), hit["payload"]) for score, hit in ranked
            if score >= get_settings().reranker_threshold][:4]
