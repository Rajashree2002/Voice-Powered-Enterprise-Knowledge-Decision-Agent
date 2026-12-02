"""Apply the additive Plant repository and mock maintenance tables."""
from pathlib import Path
from sqlalchemy import create_engine, text

from configs.settings import get_settings


def migrate():
    migration = Path(__file__).resolve().parents[1] / "ingestion/migration_v10.sql"
    engine = create_engine(get_settings().postgres_url)
    try:
        with engine.begin() as connection:
            connection.execute(text(migration.read_text(encoding="utf-8")))
    finally:
        engine.dispose()


if __name__ == "__main__":
    migrate()
    print("Plant repository and mock maintenance tables are ready.")
