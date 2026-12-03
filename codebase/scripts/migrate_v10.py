"""Apply the additive Plant database migrations."""
import json
from pathlib import Path
from sqlalchemy import create_engine, text

from configs.settings import get_settings
from ingestion.plant_corpus import spares_rows


def migrate():
    directory = Path(__file__).resolve().parents[1] / "ingestion"
    engine = create_engine(get_settings().postgres_url)
    try:
        with engine.begin() as connection:
            for name in ("migration_v10.sql", "migration_v11.sql", "migration_v12.sql", "migration_v13.sql"):
                connection.execute(text((directory / name).read_text(encoding="utf-8")))
            connection.execute(text("LOCK TABLE spares IN SHARE ROW EXCLUSIVE MODE"))
            if not connection.execute(text("SELECT 1 FROM spares LIMIT 1")).scalar():
                connection.execute(text("""
                    INSERT INTO spares (part_number, description, quantity, source_metadata)
                    VALUES (:part, :description, :quantity, CAST(:metadata AS JSONB))
                """), [{"part": row["part_no"], "description": row["description"], "quantity": row["on_hand"],
                        "metadata": json.dumps(row)} for row in spares_rows()])
    finally:
        engine.dispose()


if __name__ == "__main__":
    migrate()
    print("Plant repository, maintenance, and notification tables are ready.")
