"""Minimal PostgreSQL-compatible in-memory connection for offline tests.

There is no PostgreSQL server binary on this aarch64 sandbox, so the test
suites run the project's real migrations and domain SQL through SQLite with a
small dialect translation layer.  It supports only the SQL shapes this
codebase actually uses (see tests); it is a test double, not a general engine.
"""
import re
import sqlite3


def _translate(sql: str) -> str:
    s = sql.strip()
    # DDL dialect adjustments.
    s = s.replace("timestamptz", "text")
    s = re.sub(
        r"id\s+bigint\s+GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
        "id INTEGER PRIMARY KEY AUTOINCREMENT",
        s,
    )
    s = re.sub(r"GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
               "INTEGER PRIMARY KEY AUTOINCREMENT", s)
    s = s.replace("double precision", "real")
    s = s.replace("now()", "current_timestamp")
    s = s.replace("FOR UPDATE SKIP LOCKED", "")
    s = s.replace("FOR UPDATE", "")
    s = s.replace("FOR SHARE", "")
    s = s.replace(" = ANY(%s)", " IN (SELECT value FROM json_each(%s))")
    # Boolean checks are native in SQLite.
    return s


class Cursor:
    def __init__(self, conn):
        self._conn = conn
        self._rows = []

    def execute(self, query, params=None):
        sql = _translate(query)
        if params is None:
            params = []
        # psycopg accepts a mapping; sqlite needs a sequence for %-style params.
        if isinstance(params, dict):
            ordered = []
            for key in re.findall(r"%\((\w+)\)s", query):
                ordered.append(_coerce(params[key]))
            sql = re.sub(r"%\(\w+\)s", "?", _translate(query))
            cur = self._conn.raw.execute(sql, ordered)
        else:
            sql = re.sub(r"%s", "?", sql)
            cur = self._conn.raw.execute(sql, [_coerce(p) for p in params])
        cols = [d[0] for d in cur.description] if cur.description else []
        bool_cols = self._conn.boolean_columns(cur, query)
        normalized = []
        for row in cur.fetchall():
            record = dict(zip(cols, row))
            for col in bool_cols:
                if col in record and record[col] is not None:
                    record[col] = bool(record[col])
            normalized.append(record)
        self._rows = normalized
        self._last = cur
        return self

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    @property
    def rowcount(self):
        return self._last.rowcount


def _coerce(value):
    # psycopg Jsonb wrappers carry the raw object on .obj.
    obj = getattr(value, "obj", None)
    if obj is not None and not isinstance(value, (str, bytes, int, float, bool)):
        import json
        return json.dumps(obj)
    # JSONB payloads arrive as dicts/lists; store them as JSON text.
    if isinstance(value, (dict, list)):
        import json
        return json.dumps(value)
    if isinstance(value, bool):
        return 1 if value else 0
    return value


class Transaction:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        self._conn.raw.execute("BEGIN")
        return self._conn

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self._conn.raw.commit()
        else:
            self._conn.raw.rollback()
        return False


class FakeConn:
    # Columns declared boolean in the PostgreSQL schema.  Names are unique to
    # boolean fields, so converting by name mirrors psycopg's bool decoding.
    BOOLEAN_COLUMNS = frozenset({
        "active", "quick_release", "fast_change", "palette_match",
        "silhouette_match", "quick_fit", "accepted", "fit_eligible",
        "fitting_passed",
    })

    def __init__(self):
        self.raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.raw.execute("PRAGMA foreign_keys=ON")

    def execute(self, query, params=None):
        return Cursor(self).execute(query, params)

    def boolean_columns(self, cur, query):
        cols = [d[0] for d in cur.description] if cur.description else []
        return [c for c in cols if c in self.BOOLEAN_COLUMNS]

    def transaction(self):
        return Transaction(self)

    def close(self):
        self.raw.close()


def apply_ddl(conn, statements_sql: str):
    for stmt in _split_statements(statements_sql):
        # SQLite's ALTER TABLE only accepts one ADD COLUMN per statement.
        m = re.match(r"ALTER TABLE (\w+)\s+(.*)", stmt, flags=re.S | re.I)
        if m and re.search(r"ADD COLUMN", stmt, flags=re.I):
            table, rest = m.group(1), m.group(2)
            for col in _split_add_columns(rest):
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
            continue
        conn.execute(stmt)


def _split_add_columns(rest: str):
    body = re.sub(r"^ADD COLUMN", "", rest.strip(), flags=re.I).strip()
    parts = [p.strip() for p in re.split(r",\s*(?=ADD COLUMN)", body, flags=re.I)]
    cols = []
    for part in parts:
        part = re.sub(r"^ADD COLUMN", "", part, flags=re.I).strip()
        if part:
            cols.append(part)
    return cols


def _split_statements(text: str):
    # Strip comments and split on top-level semicolons (no functions/procedures
    # are used in these migrations).
    cleaned = re.sub(r"--.*", "", text)
    statements, buf = [], []
    for ch in cleaned:
        buf.append(ch)
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements
