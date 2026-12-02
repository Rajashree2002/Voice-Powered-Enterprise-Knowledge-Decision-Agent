"""Read the bundled synthetic Plant corpus for the app's seed paths."""
import csv
from pathlib import Path

PLANT = Path(__file__).resolve().parents[1] / "input" / "Plant"
DEPARTMENTS = (
    "Maintenance / Production", "Maintenance", "EHS", "Maintenance",
    "Stores / Maintenance", "Quality", "Maintenance / Production",
    "Maintenance / Utilities", "Maintenance", "EHS", "EHS",
)
DOCUMENT_TYPES = {"MAN": "Manual", "SOP": "SOP", "POL": "Policy", "EHS": "Safety Rules"}


def plant_documents():
    for path in sorted(PLANT.glob("*.pdf")):
        number, code, _ = path.stem.split("_", 2)
        yield path, DEPARTMENTS[int(number) - 1], DOCUMENT_TYPES[code.split("-", 1)[0]]


def corpus_rows(filename):
    with (PLANT / filename).open(encoding="utf-8-sig", newline="") as source:
        yield from csv.DictReader(source)


def spares_rows():
    for row in corpus_rows("12_spares_master.csv"):
        yield {
            **row,
            **{key: int(row[key]) for key in ("min_stock", "on_hand", "lead_time_days", "unit_cost_inr")},
        }


def history_tickets():
    for row in corpus_rows("13_work_order_history.csv"):
        description = "\n".join(
            f"{field.replace('_', ' ').capitalize()}: {row[field]}"
            for field in ("reported_text", "fault_code", "sub_code", "production_impact",
                          "actions_already_tried", "safety_status", "findings",
                          "root_cause_code", "spares_used", "downtime_min", "follow_up")
            if row[field]
        )
        yield {
            "ticket_id": row["wo_number"],
            "subject": f"{row['asset']} {row['machine_model']} alarm {row['fault_code']}",
            "description": description,
            "resolution": row["corrective_action"],
            "priority": row["priority"],
            "category": "Plant",
            "status": row["status"].lower(),
            "created_at": row["opened_at"],
            "resolved_at": row["closed_at"],
        }
