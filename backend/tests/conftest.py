import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("PROJECT_ID", "test-project")
os.environ.setdefault("JWT_SECRET", "test-secret-that-is-long-enough-0123456789")

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from tests.fakedb import FakeConn, apply_ddl, _split_statements  # noqa: E402


MIGRATIONS = sorted((BACKEND / "migrations").glob("*.sql"))


@pytest.fixture()
def conn(monkeypatch):
    db = FakeConn()
    for path in MIGRATIONS:
        apply_ddl(db, path.read_text())

    # core.jobs.enqueue takes a real connection; with the shim it just inserts a
    # jobs row, which is enough for the domain logic under test.
    from core import db as db_module
    from contextlib import contextmanager

    @contextmanager
    def fake_transaction():
        with db.transaction():
            yield db

    monkeypatch.setattr(db_module, "transaction", fake_transaction)
    db.execute(
        "INSERT INTO users(username,password,role) VALUES "
        "('operator','x','operator'),('admin','x','admin'),('viewer','x','viewer')"
    )
    yield db
    db.close()


def load_schema(conn):
    for path in MIGRATIONS:
        apply_ddl(conn, path.read_text())


def seed_users(conn):
    conn.execute(
        "INSERT INTO users(username,password,role) VALUES "
        "('operator','x','operator'),('admin','x','admin'),('viewer','x','viewer')"
    )


def seed_call(conn):
    conn.execute("INSERT INTO dress_calls(code,production) VALUES ('CALL-1','Recital')")
