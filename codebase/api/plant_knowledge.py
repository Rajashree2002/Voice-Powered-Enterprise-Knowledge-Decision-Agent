"""Review queue for technician knowledge. Approved drafts can enter normal ingestion."""
from uuid import UUID, uuid4
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy import text

from api.auth import CurrentUser, require_roles
from api.plant_actions import plant_engine

router = APIRouter(prefix="/plant/knowledge-drafts", tags=["plant"])
reviewer = require_roles("ADMIN", "IT_ADMIN", "EXECUTIVE")


class KnowledgeDraft(BaseModel):
    machine: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    symptom: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]
    steps: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


class ReviewDecision(BaseModel):
    status: Literal["approved", "rejected"]


def save_knowledge_draft(details: KnowledgeDraft, user: CurrentUser):
    draft_id = str(uuid4())
    with plant_engine().begin() as connection:
        connection.execute(text("""
            INSERT INTO plant_knowledge_drafts (draft_id, user_id, machine, symptom, steps)
            VALUES (:draft_id, :user_id, :machine, :symptom, :steps)
        """), {"draft_id": draft_id, "user_id": user.user_id, **details.model_dump()})
    return {"draft_id": draft_id, "status": "pending"}


@router.get("")
def list_drafts(user: CurrentUser = Depends(reviewer)):
    with plant_engine().connect() as connection:
        return [dict(row) for row in connection.execute(text("""
            SELECT draft_id, machine, symptom, steps, status, created_at, reviewed_at
            FROM plant_knowledge_drafts ORDER BY created_at DESC LIMIT 100
        """)).mappings()]


@router.patch("/{draft_id}")
def review_draft(draft_id: UUID, decision: ReviewDecision, user: CurrentUser = Depends(reviewer)):
    with plant_engine().begin() as connection:
        updated = connection.execute(text("""
            UPDATE plant_knowledge_drafts SET status = :status, reviewer_id = :reviewer, reviewed_at = NOW()
            WHERE draft_id = :draft_id AND status = 'pending'
            RETURNING draft_id
        """), {"status": decision.status, "reviewer": user.user_id, "draft_id": str(draft_id)}).scalar()
    if not updated:
        raise HTTPException(409, "This draft is unavailable or has already been reviewed.")
    return {"draft_id": draft_id, "status": decision.status}


@router.get("/{draft_id}/export")
def export_draft(draft_id: UUID, user: CurrentUser = Depends(reviewer)):
    from docx import Document
    from io import BytesIO

    with plant_engine().connect() as connection:
        draft = connection.execute(text("""
            SELECT machine, symptom, steps FROM plant_knowledge_drafts
            WHERE draft_id = :draft_id AND status = 'approved'
        """), {"draft_id": str(draft_id)}).mappings().first()
    if not draft:
        raise HTTPException(404, "Only approved drafts are available for ingestion.")
    document = Document()
    document.add_heading(draft["machine"], 0)
    for heading, field in (("Symptom", "symptom"), ("Resolution steps", "steps")):
        document.add_heading(heading, 1)
        document.add_paragraph(draft[field])
    output = BytesIO()
    document.save(output)
    return Response(output.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="plant-fix-{draft_id}.docx"'})
