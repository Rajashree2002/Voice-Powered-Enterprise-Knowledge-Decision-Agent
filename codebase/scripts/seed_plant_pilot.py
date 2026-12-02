"""Ingest demo Plant files through the app's normal authenticated API."""
import argparse
import csv
import getpass
from io import StringIO
from pathlib import Path
import time

import fitz
import httpx

PLANT = Path(__file__).resolve().parents[1] / "input/Plant"


def pdf_content(source):
    with fitz.open() as document:
        page = document.new_page()
        space_left = page.insert_textbox(
            fitz.Rect(55, 55, page.rect.width - 55, page.rect.height - 55),
            source.read_text(encoding="utf-8"), fontsize=12,
        )
        if space_left < 0:
            raise ValueError(f"The demo text does not fit on a page: {source.name}")
        return document.tobytes()


def json_result(response):
    response.raise_for_status()
    return response.json()


def wait_for_job(client, entry):
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        current = json_result(client.get(f"/ingest/jobs/{entry['job_id']}"))
        if current["status"] == "completed":
            return
        if current["status"] in {"failed", "cancelled"}:
            raise RuntimeError(f"{entry['filename']} ingestion ended with {current['status']}.")
        time.sleep(2)
    raise TimeoutError(f"Ingestion timed out for {entry['filename']}.")


def seed(client):
    existing = json_result(client.get("/repositories/Plant/documents", params={"limit": 100}))
    filenames = {row.get("source_file") for row in existing["documents"]}
    for source in sorted(PLANT.glob("*.txt")):
        filename = source.with_suffix(".pdf").name
        if filename in filenames:
            continue
        wait_for_job(client, json_result(client.post(
            "/ingest/file", files={"file": (filename, pdf_content(source), "application/pdf")},
            data={"repository": "Plant", "department": "Plant"},
        )))
    tickets = PLANT / "maintenance-tickets.csv"
    with tickets.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        missing = []
        for row in reader:
            lookup = json_result(client.get("/tickets/search", params={"q": row["id"], "category": "Plant"}))
            if not any(ticket["ticket_id"] == row["id"] for ticket in lookup["tickets"]):
                missing.append(row)
        if not missing:
            return
        output = StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=reader.fieldnames)
        writer.writeheader()
        writer.writerows(missing)
    wait_for_job(client, json_result(client.post(
        "/ingest/tickets", files={"file": (tickets.name, output.getvalue().encode("utf-8"), "text/csv")},
    )))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--email", required=True, help="Administrator's app email")
    args = parser.parse_args()
    with httpx.Client(base_url=args.url, timeout=30) as client:
        login = json_result(client.post("/auth/login", json={
            "email": args.email, "password": getpass.getpass("App password: "),
        }))
        client.headers["Authorization"] = f"Bearer {login['access_token']}"
        seed(client)
    print("Plant demo corpus is indexed.")
