"""Apply the additive Plant database migrations."""
from pathlib import Path
from sqlalchemy import create_engine, text

from configs.settings import get_settings


def migrate():
    directory = Path(__file__).resolve().parents[1] / "ingestion"
    engine = create_engine(get_settings().postgres_url)
    try:
        with engine.begin() as connection:
            for name in ("migration_v10.sql", "migration_v11.sql", "migration_v12.sql"):
                connection.execute(text((directory / name).read_text(encoding="utf-8")))
    finally:
        engine.dispose()


if __name__ == "__main__":
    migrate()
    print("Plant repository and maintenance tables are ready.")
