from db.database import Base, engine
from db.models import Upload, User  # noqa: F401 - ensures models are registered on Base.metadata


def init_db(drop_existing: bool = False) -> None:
    """Create all database tables (optionally dropping existing ones first)."""
    if drop_existing:
        Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


if __name__ == "__main__":
    init_db()
    print("Database initialized successfully.")