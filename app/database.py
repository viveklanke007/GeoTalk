from typing import Generator
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base
from app.config import get_settings
from app.mongo_engine import (
    MongoSession,
    get_mongo_client,
    get_mongo_db,
    init_mongo_relationships,
)

settings = get_settings()

# Base declarative class for SQLAlchemy models
Base = declarative_base()

# Session factory for MongoDB
SessionLocal = MongoSession


def get_db() -> Generator[MongoSession, None, None]:
    """Dependency that yields an active MongoDB session and ensures cleanup."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_db_connection() -> dict:
    """Verifies active connectivity to local MongoDB Community Edition."""
    try:
        client = get_mongo_client()
        client.admin.command("ping")
        info = client.server_info()
        return {
            "status": "connected",
            "alive": True,
            "version": info.get("version", "8.2.7")
        }
    except Exception as e:
        return {
            "status": "error",
            "alive": False,
            "error": str(e)
        }


# Dummy in-memory engine to satisfy any legacy `create_all(bind=engine)` invocations
engine = create_engine("sqlite:///:memory:")


def init_db():
    """Initializes MongoDB-aware lazy loaders across all model classes."""
    import app.models  # noqa: F401
    init_mongo_relationships(Base)

init_db()
