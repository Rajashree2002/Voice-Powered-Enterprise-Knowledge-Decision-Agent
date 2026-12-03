"""Role-scoped notification inbox backed by the underlying workflow records."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel
from sqlalchemy import text

from api.access_control import ADMIN_ROLES, DOCUMENT_VISIBLE, access_parameters, signed_in_roles
from api.auth import CurrentUser, get_current_user
from api.maintenance import MAINTENANCE_WORKER, PLANT_TODAY, can_review
from api.plant_actions import plant_engine

router = APIRouter(prefix="/notifications", tags=["notifications"])
NotificationKind = Literal["approval", "document", "schedule", "decision", "ticket"]
ReadFilter = Literal["all", "read", "unread"]

FEED = f"""
WITH feed AS (
    SELECT 'approval:' || r.request_id AS id, 'approval' AS kind, t.task_id::text AS target_id,
           t.title, t.asset AS detail, r.action AS state,
           (r.requested_at AT TIME ZONE 'Asia/Kolkata')::date AS event_date
    FROM maintenance_task_updates r JOIN maintenance_tasks t USING (task_id)
    WHERE :can_review AND LOWER(t.department) = LOWER(:department)
      AND r.status = 'pending' AND r.requested_by <> :viewer
    UNION ALL
    SELECT 'document:' || d.doc_id, 'document', d.doc_id::text, d.title, r.name, NULL,
           (d.ingested_at AT TIME ZONE current_setting('TimeZone') AT TIME ZONE 'Asia/Kolkata')::date
    FROM documents d LEFT JOIN repositories r ON r.repository_id = d.repository_id
    WHERE d.status = 'READY' AND {DOCUMENT_VISIBLE}
    UNION ALL
    SELECT 'schedule:' || t.task_id || ':' || t.due_date, 'schedule', t.task_id::text,
           t.title, t.asset, t.status, t.due_date
    FROM maintenance_tasks t
    WHERE :has_maintenance AND t.assigned_to = :viewer AND t.status IN ('scheduled', 'in_progress')
    UNION ALL
    SELECT 'decision:' || r.request_id, 'decision', t.task_id::text, t.title,
           NULLIF(r.review_note, ''), r.status, (r.reviewed_at AT TIME ZONE 'Asia/Kolkata')::date
    FROM maintenance_task_updates r JOIN maintenance_tasks t USING (task_id)
    WHERE :has_maintenance AND r.requested_by = :viewer AND r.status IN ('approved', 'rejected')
    UNION ALL
    SELECT 'ticket:' || t.ticket_id, 'ticket', t.ticket_id, t.subject, t.category, t.priority,
           (t.assigned_at AT TIME ZONE 'Asia/Kolkata')::date
    FROM tickets t WHERE t.assigned_to = :viewer
)
"""

WINDOW = f"""
    CASE WHEN CAST(:start AS date) IS NOT NULL THEN event_date BETWEEN :start AND :end
         WHEN kind = 'approval' THEN TRUE
         WHEN kind = 'schedule' THEN event_date BETWEEN {PLANT_TODAY} AND {PLANT_TODAY} + 6
         ELSE event_date BETWEEN {PLANT_TODAY} - 6 AND {PLANT_TODAY}
    END
"""

READ_JOIN = """LEFT JOIN notification_reads seen
    ON seen.user_id = :viewer AND seen.notification_id = feed.id"""


def viewer_parameters(user):
    roles = signed_in_roles(user)
    reviewer = can_review(user)
    return {**access_parameters(roles), "viewer": user.user_id, "can_review": reviewer,
            "has_maintenance": reviewer or not ADMIN_ROLES.union({"PLANT", MAINTENANCE_WORKER}).isdisjoint(roles),
            "department": (user.department or "").strip()}


@router.get("")
def list_notifications(
    kind: NotificationKind | None = None,
    status: ReadFilter = "all",
    start_date: date | None = None,
    end_date: date | None = None,
    page: int = Query(default=1, ge=1, le=100000),
    user: CurrentUser = Depends(get_current_user),
):
    if (start_date is None) != (end_date is None) or (start_date is not None and start_date > end_date):
        raise HTTPException(422, "Choose a start date on or before the end date.")
    params = {**viewer_parameters(user), "start": start_date, "end": end_date,
              "kind": kind, "status": status, "offset": (page - 1) * 25}
    with plant_engine().connect() as connection:
        rows = connection.execute(text(FEED + f"""
            SELECT feed.*, seen.read_at IS NOT NULL AS read
            FROM feed {READ_JOIN}
            WHERE ({WINDOW})
              AND (CAST(:kind AS text) IS NULL OR feed.kind = :kind)
              AND (:status = 'all' OR (:status = 'read') = (seen.read_at IS NOT NULL))
            ORDER BY CASE feed.kind WHEN 'approval' THEN 0 WHEN 'schedule' THEN 2 ELSE 1 END,
                     CASE WHEN feed.kind = 'schedule' THEN event_date END ASC,
                     event_date DESC, feed.id
            LIMIT 26 OFFSET :offset
        """), params).mappings().all()
    return {"notifications": [dict(row) for row in rows[:25]], "has_more": len(rows) > 25}


@router.get("/unread-count")
def notification_count(user: CurrentUser = Depends(get_current_user)):
    with plant_engine().connect() as connection:
        count = connection.execute(text(FEED + f"""
            SELECT COUNT(*) FROM feed {READ_JOIN}
            WHERE seen.notification_id IS NULL AND ({WINDOW})
        """), {**viewer_parameters(user), "start": None, "end": None}).scalar_one()
    return {"unread": count}


class NotificationRead(BaseModel):
    read: bool


@router.patch("/{notification_id}")
def set_notification_read(
    update: NotificationRead,
    notification_id: str = Path(min_length=1, max_length=110),
    user: CurrentUser = Depends(get_current_user),
):
    params = {**viewer_parameters(user), "id": notification_id}
    with plant_engine().begin() as connection:
        visible = connection.execute(text(FEED + "SELECT 1 FROM feed WHERE id = :id"), params).scalar()
        if not visible:
            raise HTTPException(404, "Notification not found.")
        if update.read:
            connection.execute(text("""
                INSERT INTO notification_reads (user_id, notification_id) VALUES (:viewer, :id)
                ON CONFLICT DO NOTHING
            """), params)
        else:
            connection.execute(text("""
                DELETE FROM notification_reads WHERE user_id = :viewer AND notification_id = :id
            """), params)
    return {"id": notification_id, "read": update.read}
