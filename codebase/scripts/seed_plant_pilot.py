"""Ingest demo Plant files through the app's normal authenticated API."""
import argparse
import csv
import getpass
from io import StringIO
import time

import httpx

from ingestion.plant_corpus import history_tickets, plant_documents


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
    for source, department, _ in plant_documents():
        if source.name in filenames:
            continue
        with source.open("rb") as pdf:
            job = json_result(client.post(
                "/ingest/file", files={"file": (source.name, pdf, "application/pdf")},
                data={"repository": "Plant", "department": department},
            ))
        wait_for_job(client, job)

    known = set()
    page = 1
    while True:
        result = json_result(client.get("/tickets", params={"category": "Plant", "page": page, "page_size": 100}))
        known.update(ticket["ticket_id"] for ticket in result["tickets"])
        if page >= result["total_pages"]:
            break
        page += 1
    missing = [ticket for ticket in history_tickets() if ticket["ticket_id"] not in known]
    if not missing:
        return
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(missing[0]))
    writer.writeheader()
    writer.writerows(missing)
    wait_for_job(client, json_result(client.post(
        "/ingest/tickets", files={"file": ("13_work_order_history.csv", output.getvalue().encode("utf-8"), "text/csv")},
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
