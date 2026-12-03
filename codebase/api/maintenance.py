"""Preventive maintenance schedules and assigned shop-floor work."""
from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import text

from api.access_control import ADMIN_ROLES, signed_in_roles
from api.auth import CurrentUser, get_current_user
from api.plant_actions import plant_engine

router = APIRouter(prefix="/maintenance", tags=["maintenance"])
PLANNER = "PLANT_MAINTENANCE_PLANNER"
MAINTENANCE_WORKER = "MAINTENANCE_WORKER"
PLANT_TODAY = "(CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata')::date"
OPEN = {"scheduled", "in_progress"}
TASK_FIELDS = "kind, asset, title, details, due_date, repeat_days, assigned_to, department"
TASK_VALUES = ":kind, :asset, :title, :details, :due_date, :repeat_days, :assigned_to, :department"
FILTERS = {
    "all": "TRUE",
    "open": "t.status IN ('scheduled', 'in_progress')",
    "overdue": f"t.status IN ('scheduled', 'in_progress') AND t.due_date < {PLANT_TODAY}",
    "completed": "t.status = 'completed'",
    "cancelled": "t.status = 'cancelled'",
    "pending": "review.status = 'pending'",
}
MAINTENANCE_ASSIGNEE = f"""is_active AND NULLIF(BTRIM(department), '') IS NOT NULL
    AND (UPPER(role) IN ('PLANT', '{MAINTENANCE_WORKER}') OR EXISTS (
        SELECT 1 FROM unnest(access_roles) AS ar(role) WHERE UPPER(ar.role) IN ('PLANT', '{MAINTENANCE_WORKER}')
    ))"""
PAGE_SIZE = 50
NOTE = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class ScheduleTask(BaseModel):
    kind: Literal["preventive", "corrective"] = "preventive"
    asset: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    details: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    due_date: date
    repeat_days: int | None = Field(default=None, ge=1, le=366)
    assigned_to: UUID

    @model_validator(mode="after")
    def preventive_repetition(self):
        if self.kind == "corrective" and self.repeat_days is not None:
            raise ValueError("Only preventive tasks can repeat.")
        return self


class TaskUpdate(BaseModel):
    action: Literal["start", "complete", "cancel"]
    completion_note: NOTE = ""


class ReviewUpdate(BaseModel):
    decision: Literal["approved", "rejected"]
    note: NOTE = ""

    @model_validator(mode="after")
    def rejection_reason(self):
        if self.decision == "rejected" and not self.note:
            raise ValueError("Explain why you are rejecting this update.")
        return self


def can_review(user):
    roles = set(signed_in_roles(user))
    return bool((user.department or "").strip() and ("MANAGER" in roles or {"PLANT", PLANNER} <= roles))


def maintenance_scope(user):
    roles = set(signed_in_roles(user))
    if roles & ADMIN_ROLES:
        return "all"
    if can_review(user):
        return "department"
    if roles & {"PLANT", MAINTENANCE_WORKER}:
        return "assigned"
    raise HTTPException(403, "Maintenance access is required.")


def can_schedule(user):
    return bool(set(signed_in_roles(user)) & ADMIN_ROLES or can_review(user))


def maintenance_user(user: CurrentUser = Depends(get_current_user)):
    maintenance_scope(user)
    return user


def require_planner(user: CurrentUser = Depends(maintenance_user)):
    if not can_schedule(user):
        raise HTTPException(403, "A department manager is required to manage schedules.")
    return user


def validate_assignee(connection, user_id, department=None):
    found = connection.execute(text(
        f"SELECT BTRIM(department) FROM users WHERE user_id = :uid AND {MAINTENANCE_ASSIGNEE} FOR SHARE"
    ), {"uid": user_id}).scalar()
    if not found or (department and found.lower() != department.lower()):
        raise HTTPException(422, "Select an active maintenance worker in the task's department.")
    return found


def task_scope(user, alias="t", owner="assigned_to"):
    scope = maintenance_scope(user)
    if scope == "all":
        return "TRUE", {}
    if scope == "department":
        return f"LOWER({alias}.department) = LOWER(:department)", {"department": user.department.strip()}
    return f"{alias}.{owner} = :owner", {"owner": user.user_id}


def scoped_task(connection, task_id, user, *, lock=False):
    predicate, params = task_scope(user)
    task = connection.execute(text(
        f"SELECT t.* FROM maintenance_tasks t WHERE task_id = :id AND {predicate}" + (" FOR UPDATE" if lock else "")
    ), {"id": task_id, **params}).mappings().one_or_none()
    if task is None:
        raise HTTPException(404, "Maintenance task not found.")
    return task


@router.get("/tasks")
def list_tasks(
    status: Literal["all", "open", "overdue", "pending", "completed", "cancelled"] = "open",
    page: int = Query(default=1, ge=1, le=100000),
    assignee: UUID | None = None,
    task: UUID | None = None,
    user: CurrentUser = Depends(maintenance_user),
):
    planner = can_schedule(user)
    predicate, params = task_scope(user)
    with plant_engine().connect() as connection:
        today = connection.execute(text(f"SELECT {PLANT_TODAY}")).scalar_one()
        rows = connection.execute(text(f"""
            SELECT t.task_id, t.kind, t.asset, t.title, t.details, t.due_date, t.repeat_days,
                   t.assigned_to, t.status, t.completed_at, t.completion_note,
                   t.department, u.username AS assignee_name, review.request_id, review.requested_by,
                   review.action AS requested_action, review.status AS update_status, review.update_note, review.review_note
            FROM maintenance_tasks t JOIN users u ON u.user_id = t.assigned_to
            LEFT JOIN LATERAL (
                SELECT r.request_id, r.requested_by, r.action, r.status, r.update_note, r.review_note
                FROM maintenance_task_updates r
                WHERE r.task_id = t.task_id AND (:planner OR r.requested_by = :viewer)
                ORDER BY (r.status = 'pending') DESC, r.requested_at DESC, r.request_id DESC LIMIT 1
            ) review ON TRUE
            WHERE ({FILTERS[status]}) AND {predicate}
              AND (CAST(:task AS UUID) IS NULL OR t.task_id = :task)
              AND (CAST(:assignee AS UUID) IS NULL OR t.assigned_to = :assignee)
            ORDER BY t.due_date {"DESC" if status in {"completed", "cancelled"} else "ASC"}, t.task_id
            LIMIT :limit OFFSET :offset
        """), {**params, "task": task, "assignee": assignee if planner else None, "viewer": user.user_id, "planner": planner,
               "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE}).mappings().all()
    return {"tasks": rows[:PAGE_SIZE], "has_more": len(rows) > PAGE_SIZE, "can_schedule": planner,
            "scope": maintenance_scope(user), "review_department": user.department.strip() if can_review(user) else None,
            "viewer_id": user.user_id, "today": today}


@router.get("/assignees")
def list_assignees(user: CurrentUser = Depends(require_planner)):
    department = user.department.strip() if maintenance_scope(user) == "department" else None
    with plant_engine().connect() as connection:
        rows = connection.execute(text(
            f"""SELECT user_id, username, BTRIM(department) AS department FROM users
            WHERE {MAINTENANCE_ASSIGNEE}
              AND (CAST(:department AS TEXT) IS NULL OR LOWER(BTRIM(department)) = LOWER(:department))
            ORDER BY username, user_id"""
        ), {"department": department}).mappings().all()
    return {"assignees": rows}


@router.post("/tasks", status_code=201)
def create_task(task: ScheduleTask, user: CurrentUser = Depends(require_planner)):
    with plant_engine().begin() as connection:
        scope = user.department.strip() if maintenance_scope(user) == "department" else None
        department = validate_assignee(connection, task.assigned_to, scope)
        task_id = connection.execute(text(f"""
            INSERT INTO maintenance_tasks ({TASK_FIELDS}, created_by)
            VALUES ({TASK_VALUES}, :created_by) RETURNING task_id
        """), {**task.model_dump(), "created_by": user.user_id, "department": department}).scalar_one()
    return {"task_id": task_id}


@router.put("/tasks/{task_id}")
def reschedule_task(task_id: UUID, form: ScheduleTask, user: CurrentUser = Depends(require_planner)):
    with plant_engine().begin() as connection:
        task = scoped_task(connection, task_id, user, lock=True)
        if task["status"] not in OPEN:
            raise HTTPException(409, "Only open maintenance tasks can be edited.")
        reject_pending_change(connection, task_id)
        validate_assignee(connection, form.assigned_to, task["department"])
        connection.execute(text(f"""
            UPDATE maintenance_tasks SET ({TASK_FIELDS}) = ({TASK_VALUES}) WHERE task_id = :id
        """), {**form.model_dump(), "id": task_id, "department": task["department"]})
    return {"task_id": task_id}


def next_due_date(due_date, repeat_days, today):
    intervals = max(1, (today - due_date).days // repeat_days + 1)
    return due_date + timedelta(days=intervals * repeat_days)


def reject_pending_change(connection, task_id):
    if connection.execute(text("""
        SELECT 1 FROM maintenance_task_updates WHERE task_id = :id AND status = 'pending'
    """), {"id": task_id}).scalar():
        raise HTTPException(409, "The pending update must be reviewed before changing this task.")


TARGET_STATUS = {"start": "in_progress", "complete": "completed", "cancel": "cancelled"}


def apply_action(connection, task, action, note, actor):
    target = TARGET_STATUS[action]
    task_id = task["task_id"]
    if task["status"] == target:
        return target
    if task["status"] not in OPEN:
        raise HTTPException(409, "This maintenance task has already been closed.")
    if target == "completed":
        connection.execute(text("""
            UPDATE maintenance_tasks
            SET status = 'completed', completion_note = :note, completed_by = :actor, completed_at = NOW()
            WHERE task_id = :id
        """), {"id": task_id, "note": note, "actor": actor})
        if task["repeat_days"]:
            today = connection.execute(text(f"SELECT {PLANT_TODAY}")).scalar_one()
            due = next_due_date(task["due_date"], task["repeat_days"], today)
            connection.execute(text(f"""
                INSERT INTO maintenance_tasks ({TASK_FIELDS}, created_by, previous_task_id)
                VALUES ({TASK_VALUES}, :created_by, :previous_task_id)
            """), {**task, "due_date": due, "previous_task_id": task_id})
    else:
        connection.execute(text("""
            UPDATE maintenance_tasks SET status = :status WHERE task_id = :id
        """), {"id": task_id, "status": target})
    return target


@router.patch("/tasks/{task_id}")
def change_task_status(task_id: UUID, update: TaskUpdate, user: CurrentUser = Depends(maintenance_user)):
    planner = can_schedule(user)
    if update.action == "cancel" and not planner:
        require_planner(user)
    with plant_engine().begin() as connection:
        task = scoped_task(connection, task_id, user, lock=True)
        if planner:
            reject_pending_change(connection, task_id)
            return {"status": apply_action(connection, task, update.action, update.completion_note, user.user_id)}
        if task["status"] == TARGET_STATUS[update.action]:
            return {"status": task["status"]}
        if task["status"] not in OPEN:
            raise HTTPException(409, "This maintenance task has already been closed.")
        pending = connection.execute(text("""
            SELECT request_id, action, update_note FROM maintenance_task_updates
            WHERE task_id = :id AND status = 'pending'
        """), {"id": task_id}).mappings().one_or_none()
        if pending:
            if pending["action"] != update.action or pending["update_note"] != update.completion_note:
                raise HTTPException(409, "This task already has an update awaiting manager approval.")
            request_id = pending["request_id"]
        else:
            request_id = connection.execute(text("""
                INSERT INTO maintenance_task_updates (task_id, requested_by, action, update_note)
                VALUES (:id, :requester, :action, :note) RETURNING request_id
            """), {"id": task_id, "requester": user.user_id, "action": update.action,
                   "note": update.completion_note}).scalar_one()
        return {"status": task["status"], "update_status": "pending", "request_id": request_id}


@router.get("/tasks/{task_id}/updates")
def task_history(task_id: UUID, user: CurrentUser = Depends(maintenance_user)):
    planner = can_schedule(user)
    with plant_engine().connect() as connection:
        scoped_task(connection, task_id, user)
        updates = connection.execute(text("""
            SELECT r.request_id, r.action, r.update_note, r.status, r.review_note,
                   r.requested_by, worker.username AS requester_name, r.requested_at,
                   r.reviewer_id, manager.username AS reviewer_name, r.reviewed_at
            FROM maintenance_task_updates r
            JOIN users worker ON worker.user_id = r.requested_by
            LEFT JOIN users manager ON manager.user_id = r.reviewer_id
            WHERE r.task_id = :id AND (:planner OR r.requested_by = :viewer)
            ORDER BY r.requested_at DESC, r.request_id DESC
        """), {"id": task_id, "planner": planner, "viewer": user.user_id}).mappings().all()
    return {"updates": updates}


@router.patch("/tasks/{task_id}/updates/{request_id}")
def review_task_update(task_id: UUID, request_id: UUID, review: ReviewUpdate,
                       user: CurrentUser = Depends(maintenance_user)):
    if not can_review(user):
        raise HTTPException(403, "Only a manager of the task's department can review updates.")
    with plant_engine().begin() as connection:
        task = scoped_task(connection, task_id, user, lock=True)
        if task["department"].lower() != user.department.strip().lower():
            raise HTTPException(404, "Maintenance task not found.")
        request = connection.execute(text("""
            SELECT * FROM maintenance_task_updates WHERE task_id = :id AND request_id = :request
        """), {"id": task_id, "request": request_id}).mappings().one_or_none()
        if not request:
            raise HTTPException(404, "Task update not found.")
        if str(request["requested_by"]) == user.user_id:
            raise HTTPException(403, "You cannot review your own update.")
        if request["status"] != "pending":
            if request["status"] == review.decision:
                return {"update_status": request["status"], "status": task["status"]}
            raise HTTPException(409, "This update has already been reviewed.")
        status = task["status"]
        if review.decision == "approved":
            status = apply_action(connection, task, request["action"], request["update_note"], request["requested_by"])
        connection.execute(text("""
            UPDATE maintenance_task_updates SET status = :decision, reviewer_id = :reviewer,
                review_note = :note, reviewed_at = NOW() WHERE request_id = :request
        """), {"decision": review.decision, "reviewer": user.user_id, "note": review.note, "request": request_id})
    return {"update_status": review.decision, "status": status}


@router.get("/work-orders")
def list_work_orders(page: int = Query(default=1, ge=1, le=100000),
                     user: CurrentUser = Depends(maintenance_user)):
    predicate, params = task_scope(user, alias="w", owner="user_id")
    with plant_engine().connect() as connection:
        rows = connection.execute(text(f"""
            SELECT w.order_id, w.kind, w.machine, w.fault, w.priority, w.department, w.created_at,
                   u.username AS submitted_by
            FROM work_orders w JOIN users u ON u.user_id = w.user_id
            WHERE {predicate} ORDER BY w.created_at DESC, w.order_id LIMIT :limit OFFSET :offset
        """), {**params, "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE}).mappings().all()
    return {"work_orders": rows[:PAGE_SIZE], "has_more": len(rows) > PAGE_SIZE}
