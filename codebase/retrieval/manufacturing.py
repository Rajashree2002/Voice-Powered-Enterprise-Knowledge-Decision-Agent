"""The curated manufacturing knowledge base and its independent Qdrant index."""
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from configs.settings import get_settings
from ingestion.idp_pipeline import Chunk, chunk_document, process_pdf
from ingestion.plant_corpus import history_tickets, plant_documents, spares_rows
from retrieval.vector_store import VectorStore

def corpus_id(key):
    return str(uuid5(NAMESPACE_URL, "sriperumbudur-corpus/" + key))


def knowledge_chunks():
    access = {"repository": "Plant", "access_roles": ["PLANT"], "doc_origin": "INTERNAL"}
    for path, department, doc_type in plant_documents():
        document = process_pdf(str(path))
        document.doc_id = corpus_id(path.name)
        document.source_file = path.name
        for index, chunk in enumerate(chunk_document(document, doc_type, department)):
            chunk.chunk_id = corpus_id(f"{path.name}/{index}")
            chunk.repository = access["repository"]
            chunk.access_roles = access["access_roles"]
            chunk.doc_origin = access["doc_origin"]
            yield chunk
    inventory = "12_spares_master.csv"
    for index, part in enumerate(spares_rows()):
        identifier = part["part_no"]
        yield Chunk(chunk_id=corpus_id(identifier), doc_id=corpus_id(inventory), chunk_index=index,
                    content="\n".join(f"{key.replace('_', ' ').capitalize()}: {value}" for key, value in part.items()),
                    section_title=f"{identifier} {part['description']}", source_file=inventory,
                    department="Stores / Maintenance", doc_type="Inventory", **access)
    history = "13_work_order_history.csv"
    for index, ticket in enumerate(history_tickets()):
        identifier = ticket["ticket_id"]
        yield Chunk(chunk_id=corpus_id(identifier), doc_id=corpus_id(history), chunk_index=index, ticket_id=identifier,
                    content=f"{identifier} {ticket['subject']}\n{ticket['description']}\n{ticket['resolution']}",
                    section_title=ticket["subject"], source_file=history, category="Plant", department="Maintenance",
                    doc_type="Ticket", **access)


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
