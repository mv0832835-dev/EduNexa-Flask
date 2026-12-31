"""Database models package for EduNexa."""
from models.db import get_db, init_db, query_all, query_one, execute_db, is_postgres

__all__ = ["get_db", "init_db", "query_all", "query_one", "execute_db", "is_postgres"]
