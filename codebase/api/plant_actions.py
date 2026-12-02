"""Mock maintenance actions shared by HTTP routes and the voice gateway."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import hmac
from uuid import UUID, uuid4
from typing import Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import create_engine, text
from typing_extensions import Annotated

from api.auth import CurrentUser, get_auth_service, require_roles
from configs.settings import get_settings

router = APIRouter(tags=["plant"])
plant_user = require_roles("PLANT", "ADMIN", "IT_ADMIN", "EXECUTIVE")


class OrderDetails(BaseModel):
    machine: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    fault: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    priority: Literal["low", "medium", "high"]
    kind: Literal["work_order", "fault_log"] = "work_order"


class OrderConfirmation(BaseModel):
    draft_token: str = Field(max_length=5000)
    confirmed: Literal[True]


@lru_cache
def plant_engine():
    return create_engine(get_settings().postgres_url, pool_pre_ping=True)


def draft_signing_key() -> bytes:
    return hmac.digest(get_settings().secret_key.encode(), b"plant-order-draft", hashlib.sha256)


def draft_order(details: OrderDetails, user: CurrentUser) -> dict:
    return {
        **details.model_dump(),
        "draft_token": jwt.encode(
            {"sub": user.user_id, "order_id": str(uuid4()), "order": details.model_dump(),
             "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
            draft_signing_key(), algorithm="HS256",
        ),
    }


def submit_order(draft_token: str, user: CurrentUser) -> dict:
    try:
        draft = jwt.decode(draft_token, draft_signing_key(), algorithms=["HS256"])
    except jwt.InvalidTokenError as error:
        raise HTTPException(400, "The work-order draft is invalid or expired.") from error
    if draft["sub"] != user.user_id:
        raise HTTPException(403, "This work-order draft does not belong to the signed-in user.")
    order = OrderDetails.model_validate(draft["order"])
    order_id = str(UUID(draft["order_id"]))
    with plant_engine().begin() as connection:
        inserted = connection.execute(text("""
            INSERT INTO work_orders (order_id, user_id, machine, fault, priority, kind, department)
            SELECT :order_id, user_id, :machine, :fault, :priority, :kind,
                   COALESCE(NULLIF(BTRIM(department), ''), 'Maintenance')
            FROM users WHERE user_id = :user_id
            ON CONFLICT (order_id) DO NOTHING
            RETURNING order_id
        """), {"order_id": order_id, "user_id": user.user_id, **order.model_dump()}).scalar()
    if inserted:
        get_auth_service().log_audit(user.user_id, f"plant_{order.kind}_submitted", query_text=order_id)
    return {"order_id": order_id, **order.model_dump()}


@router.post("/work-orders/draft")
def work_order_draft(details: OrderDetails, user: CurrentUser = Depends(plant_user)):
    return draft_order(details, user)


@router.post("/work-orders/submit")
def work_order_submit(confirmation: OrderConfirmation, user: CurrentUser = Depends(plant_user)):
    return submit_order(confirmation.draft_token, user)


@router.get("/spares")
def list_spares(q: str = Query(min_length=1, max_length=120), user: CurrentUser = Depends(plant_user)):
    if not q.strip():
        raise HTTPException(422, "Enter a spare part number or description.")
    with plant_engine().connect() as connection:
        rows = connection.execute(text("""
            SELECT part_number, description, quantity, source_metadata FROM spares
            WHERE POSITION(LOWER(:query) IN LOWER(part_number || ' ' || description)) > 0
            ORDER BY part_number LIMIT 10
        """), {"query": q.strip()}).mappings()
        return [{**row["source_metadata"], "part_number": row["part_number"],
                 "description": row["description"], "quantity": row["quantity"]} for row in rows]
