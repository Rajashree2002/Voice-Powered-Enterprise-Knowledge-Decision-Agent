"""Interactive ticket submission and automatic assignment."""
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text

from api.access_control import ADMIN_ROLES, REPOSITORY_ROLE_MAP, TICKET_VISIBLE, access_parameters, signed_in_roles
from api.auth import CurrentUser, get_current_user
from api.plant_actions import plant_engine

router = APIRouter(prefix="/tickets", tags=["tickets"])
TicketCategory = Literal["Plant", "IT", "Engineering", "HR", "Finance", "Projects"]
TicketPriority = Literal["low", "medium", "high"]


class TicketDraft(BaseModel):
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    category: TicketCategory = "Plant"
    priority: TicketPriority = "medium"


class TicketSubmission(TicketDraft):
    # A stable ID lets the same form or voice confirmation retry safely.
    submission_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None


@router.post("", status_code=201)
def submit_ticket(ticket: TicketSubmission, user: CurrentUser = Depends(get_current_user)):
    signed_in_roles(user)
    ticket_id = "REQ-" + (ticket.submission_id or uuid4().hex).upper()
    params = {"id": ticket_id, "viewer": user.user_id, **ticket.model_dump(exclude={"submission_id"})}
    with plant_engine().begin() as connection:
        # Serialize assignment across categories so concurrent submissions see each other's load.
        connection.execute(text("SELECT pg_advisory_xact_lock(31782, 1301)"))
        existing = connection.execute(text("""
            SELECT t.ticket_id, t.requester_id, u.username AS assignee_name
            FROM tickets t LEFT JOIN users u ON u.user_id = t.assigned_to WHERE t.ticket_id = :id
        """), params).mappings().one_or_none()
        if existing:
            if str(existing["requester_id"]) != user.user_id:
                raise HTTPException(409, "This submission ID is already in use.")
            return {"ticket_id": ticket_id, "assignee_name": existing["assignee_name"]}

        assignee = connection.execute(text("""
            WITH candidates AS (
                SELECT u.user_id, u.username, u.role, u.department,
                       ARRAY[UPPER(u.role)] || ARRAY(SELECT UPPER(r) FROM unnest(u.access_roles) AS r) AS roles
                FROM users u WHERE u.is_active
            )
            SELECT c.user_id, c.username FROM candidates c
            WHERE c.roles && CAST(:eligible AS text[]) OR c.roles && CAST(:admins AS text[])
            ORDER BY
                CASE WHEN c.roles && CAST(:eligible AS text[]) THEN 0 ELSE 1 END,
                (c.user_id = :viewer),
                CASE WHEN LOWER(BTRIM(c.department)) = LOWER(:department) THEN 0 ELSE 1 END,
                CASE WHEN c.roles && CAST(:preferred AS text[]) THEN 0 ELSE 1 END,
                (SELECT COUNT(*) FROM tickets t WHERE t.assigned_to = c.user_id
                    AND LOWER(t.status) IN ('open', 'pending', 'in progress', 'in_progress')),
                c.user_id
            LIMIT 1
        """), {**params, "eligible": REPOSITORY_ROLE_MAP[ticket.category], "admins": sorted(ADMIN_ROLES),
               "preferred": ["MANAGER", "PLANT_MAINTENANCE_PLANNER"] if ticket.category == "Plant" else ["MANAGER"],
               "department": (user.department or "").strip() if ticket.category == "Plant" else ticket.category},
        ).mappings().one_or_none()
        if not assignee:
            raise HTTPException(409, "No active assignee is available for this ticket category.")
        connection.execute(text("""
            INSERT INTO tickets (ticket_id, subject, description, priority, category, status,
                                 requester_id, requester_email, assigned_to, assigned_at, created_at, source_system)
            VALUES (:id, :subject, :description, :priority, :category, 'open', :viewer, :email,
                    :assignee, NOW(), NOW(), 'APP')
        """), {**params, "assignee": assignee["user_id"], "email": user.email})
    return {"ticket_id": ticket_id, "assignee_name": assignee["username"]}


@router.get("/detail/{ticket_id}")
def ticket_detail(ticket_id: str, user: CurrentUser = Depends(get_current_user)):
    visibility = access_parameters(signed_in_roles(user))
    with plant_engine().connect() as connection:
        row = connection.execute(text(f"""
            SELECT t.ticket_id, t.subject, t.description, t.priority, t.category, t.status,
                   t.resolution, u.username AS assignee_name
            FROM tickets t LEFT JOIN users u ON u.user_id = t.assigned_to
            WHERE t.ticket_id = :id AND (t.assigned_to = :viewer OR t.requester_id = :viewer OR {TICKET_VISIBLE})
        """), {**visibility, "viewer": user.user_id, "id": ticket_id}).mappings().one_or_none()
    if not row:
        raise HTTPException(404, "Ticket not found.")
    return dict(row)


@router.get("/mine")
def my_tickets(page: int = Query(default=1, ge=1, le=100000), user: CurrentUser = Depends(get_current_user)):
    signed_in_roles(user)
    with plant_engine().connect() as connection:
        rows = connection.execute(text("""
            SELECT ticket_id, subject, priority, category, status,
                   COALESCE(assigned_to = :viewer, FALSE) AS assigned_to_me
            FROM tickets WHERE requester_id = :viewer OR assigned_to = :viewer
            ORDER BY assigned_at DESC NULLS LAST, ticket_id LIMIT 21 OFFSET :offset
        """), {"viewer": user.user_id, "offset": (page - 1) * 20}).mappings().all()
    return {"tickets": [dict(row) for row in rows[:20]], "has_more": len(rows) > 20}
