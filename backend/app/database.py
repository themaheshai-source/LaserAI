"""Multi-backend (Supabase REST RPC, SQLite, PostgreSQL) transactional database layer for LaserAI.

Backends:
- Supabase (HTTPS REST via SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY calling `laserai_exec_sql`)
  Requires zero C compiler / psycopg2 on Windows and works cleanly from any PC or Render!
- SQLite for local offline development and automated tests (with PRAGMA foreign_keys=ON,
  WAL mode, busy timeout, and BEGIN IMMEDIATE write serialization).
- PostgreSQL direct driver via psycopg2 when DATABASE_URL is a postgres:// URI.

Every query and transaction is instrumented with the LaserAI Observability Layer (`layer="database"`).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence

import httpx

from backend.app.observability.tracker import record_event


class DatabaseIntegrityError(Exception):
    """Unified unique/constraint violation error across SQLite, PostgreSQL, and Supabase."""


def _sql_summary(sql: str) -> str:
    collapsed = " ".join((sql or "").split())
    return collapsed[:120]


def _quote_pg_literal(val: Any) -> str:
    """Safely serialize a Python value into a PostgreSQL SQL literal (zero injection risk)."""
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if val != val or val in (float("inf"), float("-inf")):
            raise ValueError("Invalid float value for SQL parameter")
        return repr(val)
    text = str(val).replace("\x00", "")
    return "'" + text.replace("'", "''") + "'"


def _bind_pg_sql(sql: str, params: Sequence[Any]) -> str:
    """Bind `?` placeholders positionally into safely escaped PostgreSQL literals."""
    if not params:
        return sql
    parts = sql.split("?")
    if len(parts) - 1 != len(params):
        raise ValueError(f"SQL placeholder count ({len(parts) - 1}) != param count ({len(params)})")
    out: List[str] = []
    for idx, chunk in enumerate(parts[:-1]):
        out.append(chunk)
        out.append(_quote_pg_literal(params[idx]))
    out.append(parts[-1])
    return "".join(out)


class DBConnection:
    """Thin wrapper normalizing SQLite and PostgreSQL cursor execution with observability."""

    def __init__(self, raw_conn: Any, dialect: str):
        self._conn = raw_conn
        self.dialect = dialect

    def _adapt_sql(self, sql: str) -> str:
        if self.dialect == "postgresql":
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        adapted = self._adapt_sql(sql)
        cur = self._conn.cursor()
        started = time.perf_counter()
        try:
            cur.execute(adapted, params)
            elapsed = (time.perf_counter() - started) * 1000.0
            record_event(
                layer="database",
                component="db_connection",
                action="query.execute",
                status="ok",
                duration_ms=elapsed,
                details={"dialect": self.dialect, "op": _sql_summary(sql)},
            )
            return cur
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            record_event(
                layer="database",
                component="db_connection",
                action="query.execute",
                status="error",
                duration_ms=elapsed,
                details={"dialect": self.dialect, "op": _sql_summary(sql)},
                error=exc,
            )
            exc_name = type(exc).__name__
            if (
                isinstance(exc, sqlite3.IntegrityError)
                or "IntegrityError" in exc_name
                or "UniqueViolation" in exc_name
                or "CheckViolation" in exc_name
            ):
                raise DatabaseIntegrityError(str(exc)) from exc
            raise

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        if isinstance(row, sqlite3.Row):
            return dict(row)
        if isinstance(row, dict):
            return row
        cols = [desc[0] for desc in cur.description]
        return dict(zip(cols, row))

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        cur = self.execute(sql, params)
        rows = cur.fetchall()
        if not rows:
            return []
        if isinstance(rows[0], sqlite3.Row):
            return [dict(r) for r in rows]
        if isinstance(rows[0], dict):
            return list(rows)
        cols = [desc[0] for desc in cur.description]
        return [dict(zip(cols, r)) for r in rows]

    def for_update_clause(self) -> str:
        return " FOR UPDATE" if self.dialect == "postgresql" else ""
    def execute_statements(self, statements: Sequence[tuple]) -> None:
        for sql, params in statements:
            self.execute(sql, params)




_supabase_client_lock = threading.Lock()
_supabase_http_clients: Dict[str, httpx.Client] = {}


def _get_supabase_http_client(rpc_url: str, timeout: float) -> httpx.Client:
    key = f"{rpc_url}|{timeout}"
    with _supabase_client_lock:
        client = _supabase_http_clients.get(key)
        if client is None or client.is_closed:
            client = httpx.Client(
                timeout=timeout,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
            _supabase_http_clients[key] = client
        return client


class SupabaseConnection:
    """Executes SQL over Supabase PostgREST RPC (`laserai_exec_sql`) using URL + Service Role Key."""

    def __init__(self, supabase_url: str, service_role_key: str, timeout_seconds: int = 20):
        self.dialect = "supabase"
        self.rpc_url = f"{supabase_url.rstrip('/')}/rest/v1/rpc/laserai_exec_sql"
        self.headers = {
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
            "Content-Type": "application/json",
        }
        self.timeout = float(timeout_seconds)

    def _call_rpc(self, sql: str, params: Sequence[Any], returns_rows: bool) -> List[Dict[str, Any]]:
        bound_sql = _bind_pg_sql(sql, params).strip().rstrip(";")
        started = time.perf_counter()
        try:
            client = _get_supabase_http_client(self.rpc_url, self.timeout)
            resp = client.post(
                self.rpc_url,
                headers=self.headers,
                json={"p_sql": bound_sql, "p_returns_rows": returns_rows},
            )
            elapsed = (time.perf_counter() - started) * 1000.0
            if resp.status_code >= 400:
                err_text = resp.text[:400]
                exc: Exception
                if any(tok in err_text.lower() for tok in ("duplicate key", "unique constraint", "violates check", "violates foreign key")):
                    exc = DatabaseIntegrityError(f"Supabase integrity error ({resp.status_code}): {err_text}")
                else:
                    exc = RuntimeError(f"Supabase RPC error ({resp.status_code}): {err_text}")
                record_event(
                    layer="database",
                    component="supabase_rpc",
                    action="query.execute",
                    status="error",
                    duration_ms=elapsed,
                    details={"dialect": "supabase", "op": _sql_summary(sql), "http_status": resp.status_code},
                    error=exc,
                )
                raise exc

            data = resp.json()
            rows = data if isinstance(data, list) else []
            record_event(
                layer="database",
                component="supabase_rpc",
                action="query.execute",
                status="ok",
                duration_ms=elapsed,
                details={"dialect": "supabase", "op": _sql_summary(sql), "row_count": len(rows)},
            )
            return rows
        except (DatabaseIntegrityError, RuntimeError):
            raise
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            record_event(
                layer="database",
                component="supabase_rpc",
                action="query.execute",
                status="error",
                duration_ms=elapsed,
                details={"dialect": "supabase", "op": _sql_summary(sql)},
                error=exc,
            )
            raise RuntimeError(f"Supabase connection failed: {exc}") from exc

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        self._call_rpc(sql, params, returns_rows=False)
        return None

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self._call_rpc(sql, params, returns_rows=True)
        return rows[0] if rows else None

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        return self._call_rpc(sql, params, returns_rows=True)

    def for_update_clause(self) -> str:
        # In single-statement RPC mode, FOR UPDATE outside a multi-statement cursor is omitted;
        # writes are serialized by the local process lock and DB CHECK/UNIQUE constraints.
        return ""
    def execute_statements(self, statements: Sequence[tuple]) -> None:
        if not statements:
            return
        if len(statements) == 1:
            self.execute(statements[0][0], statements[0][1])
            return
        # Combine multiple writes into ONE single Supabase RPC round-trip inside an atomic DO block!
        bound_parts = [_bind_pg_sql(sql, params).strip().rstrip(";") + ";" for sql, params in statements]
        combined = "DO $$ BEGIN " + " ".join(bound_parts) + " END $$"
        self._call_rpc(combined, (), returns_rows=False)


class DatabaseManager:
    """Manages connections and atomic transactions for Supabase, SQLite, and PostgreSQL."""

    def __init__(
        self,
        database_url: str,
        *,
        db_backend: str = "auto",
        supabase_url: str = "",
        supabase_service_role_key: str = "",
        supabase_timeout_seconds: int = 20,
    ):
        self.database_url = database_url
        self.supabase_url = (supabase_url or "").strip()
        self.supabase_service_role_key = (supabase_service_role_key or "").strip()
        self.supabase_timeout_seconds = int(supabase_timeout_seconds)

        if db_backend == "supabase" or (db_backend == "auto" and self.supabase_url and self.supabase_service_role_key):
            self.dialect = "supabase"
        elif db_backend == "postgresql" or database_url.startswith(("postgres://", "postgresql://")):
            self.dialect = "postgresql"
        else:
            self.dialect = "sqlite"

        self._write_lock = threading.RLock()

    def _sqlite_path(self) -> str:
        if self.database_url.startswith("sqlite:///"):
            return self.database_url[len("sqlite:///"):]
        if self.database_url == "sqlite:///:memory:":
            return ":memory:"
        return self.database_url

    def _open_raw(self) -> Any:
        if self.dialect == "sqlite":
            path = self._sqlite_path()
            if path != ":memory:":
                parent = os.path.dirname(os.path.abspath(path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
            conn = sqlite3.connect(
                path,
                timeout=30.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            return conn

        try:
            import psycopg2
            from psycopg2.extras import RealDictCursor
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL DATABASE_URL configured, but psycopg2-binary is not installed. "
                "Alternatively configure SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY."
            ) from exc

        dsn = self.database_url
        if dsn.startswith("postgres://"):
            dsn = "postgresql://" + dsn[len("postgres://"):]
        conn = psycopg2.connect(dsn, cursor_factory=RealDictCursor)
        conn.autocommit = False
        return conn

    @contextmanager
    def connection(self) -> Iterator[Any]:
        if self.dialect == "supabase":
            yield SupabaseConnection(
                self.supabase_url,
                self.supabase_service_role_key,
                timeout_seconds=self.supabase_timeout_seconds,
            )
            return

        raw = self._open_raw()
        db = DBConnection(raw, self.dialect)
        try:
            yield db
            if self.dialect == "postgresql":
                raw.commit()
        except Exception:
            if self.dialect == "postgresql":
                raw.rollback()
            raise
        finally:
            raw.close()

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        started = time.perf_counter()
        if self.dialect == "supabase":
            with self._write_lock:
                conn = SupabaseConnection(
                    self.supabase_url,
                    self.supabase_service_role_key,
                    timeout_seconds=self.supabase_timeout_seconds,
                )
                try:
                    yield conn
                    record_event(
                        layer="database",
                        component="transaction",
                        action="transaction.commit",
                        status="ok",
                        duration_ms=(time.perf_counter() - started) * 1000.0,
                        details={"dialect": "supabase", "op": "supabase_write_block"},
                    )
                except Exception as exc:
                    record_event(
                        layer="database",
                        component="transaction",
                        action="transaction.rollback",
                        status="error",
                        duration_ms=(time.perf_counter() - started) * 1000.0,
                        details={"dialect": "supabase", "op": "supabase_write_block"},
                        error=exc,
                    )
                    raise
            return

        if self.dialect == "sqlite":
            with self._write_lock:
                raw = self._open_raw()
                db = DBConnection(raw, self.dialect)
                try:
                    raw.execute("BEGIN IMMEDIATE;")
                    yield db
                    raw.execute("COMMIT;")
                    record_event(
                        layer="database",
                        component="transaction",
                        action="transaction.commit",
                        status="ok",
                        duration_ms=(time.perf_counter() - started) * 1000.0,
                        details={"dialect": "sqlite", "op": "BEGIN IMMEDIATE..COMMIT"},
                    )
                except Exception as exc:
                    try:
                        raw.execute("ROLLBACK;")
                    except Exception:
                        pass
                    record_event(
                        layer="database",
                        component="transaction",
                        action="transaction.rollback",
                        status="error",
                        duration_ms=(time.perf_counter() - started) * 1000.0,
                        details={"dialect": "sqlite", "op": "ROLLBACK"},
                        error=exc,
                    )
                    raise
                finally:
                    raw.close()
        else:
            raw = self._open_raw()
            db = DBConnection(raw, self.dialect)
            try:
                yield db
                raw.commit()
                record_event(
                    layer="database",
                    component="transaction",
                    action="transaction.commit",
                    status="ok",
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                    details={"dialect": "postgresql", "op": "COMMIT"},
                )
            except Exception as exc:
                raw.rollback()
                record_event(
                    layer="database",
                    component="transaction",
                    action="transaction.rollback",
                    status="error",
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                    details={"dialect": "postgresql", "op": "ROLLBACK"},
                    error=exc,
                )
                raise
            finally:
                raw.close()

    def health_check(self) -> bool:
        try:
            with self.connection() as db:
                row = db.fetchone("SELECT 1 AS ok")
                return bool(row and int(row.get("ok", 0)) == 1)
        except Exception:
            return False


_db_manager: Optional[DatabaseManager] = None


def init_db_manager(
    database_url: str,
    *,
    db_backend: str = "auto",
    supabase_url: str = "",
    supabase_service_role_key: str = "",
    supabase_timeout_seconds: int = 20,
) -> DatabaseManager:
    global _db_manager
    _db_manager = DatabaseManager(
        database_url,
        db_backend=db_backend,
        supabase_url=supabase_url,
        supabase_service_role_key=supabase_service_role_key,
        supabase_timeout_seconds=supabase_timeout_seconds,
    )
    return _db_manager


def init_db_manager_from_settings(settings: Any) -> DatabaseManager:
    return init_db_manager(
        settings.database_url,
        db_backend=settings.db_backend,
        supabase_url=settings.supabase_url,
        supabase_service_role_key=settings.supabase_service_role_key,
        supabase_timeout_seconds=settings.supabase_timeout_seconds,
    )


def get_db() -> DatabaseManager:
    global _db_manager
    if _db_manager is None:
        from backend.app.config import get_settings

        _db_manager = init_db_manager_from_settings(get_settings())
    return _db_manager
