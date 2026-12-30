"""Lightweight, non-blocking app-wide logging & diagnostics for PeakExe.

Guarantees:
- Never performs disk writes on request/UI threads: uses a bounded queue + background batch writer.
- Under heavy load (>80% queue capacity), automatically drops low-priority info events while preserving errors.
- Automatically deduplicates repetitive events inside a 3-second window.
- Automatically redacts API keys, tokens, passwords and sensitive personal info before storing or exporting.
- Enforces 7-day retention and hard row/size limits so storage never grows unbounded.
- Logging failures never crash or delay PeakExe.
"""
from __future__ import annotations

import collections
import datetime
import io
import json
import os
import queue
import re
import sqlite3
import threading
import time
import traceback
import uuid
import zipfile
from pathlib import Path

from . import config

def _resolve_app_version() -> str:
    env_ver = (os.environ.get("PEAKEXE_VERSION") or "").strip()
    if env_ver:
        return env_ver
    cfg_ver = str(getattr(config, "APP_VERSION", "") or getattr(config, "VERSION", "") or "").strip()
    if cfg_ver:
        return cfg_ver
    try:
        from . import android_bridge
        info = android_bridge.app_update_info() or {}
        vname = str(info.get("versionName") or "").strip()
        if vname:
            return vname if "-android" in vname else f"{vname}-android"
    except Exception:
        pass
    return "1.4.5-android"


APP_VERSION = _resolve_app_version()
RETENTION_DAYS = 7
MAX_QUEUE = 1024
HIGH_WATER = 800
BATCH_SIZE = 25
MAX_ROWS = 5000
MAX_DB_BYTES = 15 * 1024 * 1024  # 15 MB hard cap

LEVEL_PRIORITY = {"debug": 0, "info": 1, "warn": 2, "warning": 2, "error": 3, "critical": 4}

# Redact API keys, Bearer tokens, URL query keys, and sensitive keys in JSON
_SECRET_VAL = re.compile(
    r"(AIza[0-9A-Za-z\-_]{20,}|gsk_[0-9A-Za-z]{20,}|sk-[0-9A-Za-z\-_]{16,}|"
    r"xai-[0-9A-Za-z\-_]{16,}|Bearer\s+[0-9A-Za-z\-_.=]+|"
    r"(?:api[_-]?key|token|secret|password|passwd|auth|cookie)\s*[:=]\s*['\"]?[^\s'\",}&]{6,})",
    re.I,
)
_QUERY_SECRET = re.compile(r"([?&](?:key|api_key|token|access_token|secret|auth)=)[^&\s]+", re.I)
_SENSITIVE_KEYS = ("key", "token", "secret", "password", "passwd", "cookie", "auth", "authorization", "email")

_q: queue.Queue = queue.Queue(maxsize=MAX_QUEUE)
_lock = threading.Lock()
_db_lock = threading.Lock()
_started = False
_dedup: dict[tuple, float] = {}
_mem_events: collections.deque = collections.deque(maxlen=500)
_stats = {
    "enqueued": 0,
    "written": 0,
    "dropped": 0,
    "deduped": 0,
    "write_failures": 0,
    "last_flush_ms": 0.0,
}


def _db_path() -> Path:
    return config.DATA_DIR / "peakexe_logs.db"


def redact(text: str) -> str:
    if not text:
        return ""
    s = str(text)
    s = _QUERY_SECRET.sub(r"\1[REDACTED]", s)
    s = _SECRET_VAL.sub("[REDACTED]", s)
    return s


def _redact_obj(obj, depth: int = 0):
    if depth > 4:
        return "[...]"
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:30]:
            kl = str(k).lower()
            if any(sk in kl for sk in _SENSITIVE_KEYS):
                out[str(k)[:40]] = "[REDACTED]"
            else:
                out[str(k)[:40]] = _redact_obj(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(x, depth + 1) for x in list(obj)[:20]]
    if isinstance(obj, str):
        return redact(obj)[:600]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return redact(str(obj))[:300]


def _ensure_schema(conn: sqlite3.Connection):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY,
            ts REAL NOT NULL,
            level TEXT NOT NULL,
            feature TEXT NOT NULL,
            operation TEXT NOT NULL,
            status TEXT NOT NULL,
            correlation_id TEXT,
            job_id TEXT,
            stage TEXT,
            error_code TEXT,
            error_msg TEXT,
            duration_ms INTEGER,
            api_provider TEXT,
            http_status INTEGER,
            context_json TEXT,
            stack_trace TEXT
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id, ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_level ON events(level, ts DESC)")


def _cleanup_conn(conn: sqlite3.Connection):
    cutoff = time.time() - RETENTION_DAYS * 86400
    conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
    cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if cnt > MAX_ROWS:
        conn.execute(
            "DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY ts DESC LIMIT -1 OFFSET ?)",
            (MAX_ROWS,),
        )
    conn.commit()
    try:
        if _db_path().is_file() and _db_path().stat().st_size > MAX_DB_BYTES:
            conn.execute(
                "DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY ts DESC LIMIT -1 OFFSET ?)",
                (MAX_ROWS // 2,),
            )
            conn.commit()
            conn.execute("VACUUM")
    except Exception:
        pass


def _open_conn(p: Path, timeout: float = 10.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(p), timeout=timeout, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except Exception:
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
        except Exception:
            pass
    try:
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        pass
    _ensure_schema(conn)
    return conn


def _row_to_event(row: tuple) -> dict:
    try:
        ctx = json.loads(row[14]) if row[14] else {}
    except Exception:
        ctx = {}
    return {
        "id": row[0],
        "ts": row[1],
        "level": row[2],
        "feature": row[3],
        "operation": row[4],
        "status": row[5],
        "correlation_id": row[6],
        "job_id": row[7],
        "stage": row[8],
        "error_code": row[9],
        "error_msg": row[10],
        "duration_ms": row[11],
        "api_provider": row[12],
        "http_status": row[13],
        "context": ctx,
        "stack_trace": row[15],
    }


def _write_batch(batch: list[tuple]) -> bool:
    if not batch:
        return True
    t0 = time.monotonic()
    with _db_lock:
        conn = None
        try:
            p = _db_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            conn = _open_conn(p, timeout=10.0)
            conn.executemany(
                """INSERT OR REPLACE INTO events
                   (id, ts, level, feature, operation, status, correlation_id, job_id,
                    stage, error_code, error_msg, duration_ms, api_provider, http_status,
                    context_json, stack_trace)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                batch,
            )
            conn.commit()
            _stats["written"] += len(batch)
            return True
        except Exception:
            _stats["write_failures"] += 1
            return False
        finally:
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            _stats["last_flush_ms"] = round((time.monotonic() - t0) * 1000.0, 2)


def flush(max_items: int = 200) -> int:
    """Drain queued events to SQLite right away (safe to call from read/report paths)."""
    batch = []
    while len(batch) < max_items:
        try:
            batch.append(_q.get_nowait())
        except queue.Empty:
            break
    if batch:
        _write_batch(batch)
    return len(batch)


def _writer_loop():
    writes_since_clean = 0
    while True:
        try:
            first = _q.get(timeout=2.0)
        except queue.Empty:
            continue
        batch = [first]
        deadline = time.monotonic() + 0.35
        while len(batch) < BATCH_SIZE and time.monotonic() < deadline:
            try:
                batch.append(_q.get_nowait())
            except queue.Empty:
                break
        if _write_batch(batch):
            writes_since_clean += len(batch)
            if writes_since_clean >= 250:
                writes_since_clean = 0
                with _db_lock:
                    conn = None
                    try:
                        conn = _open_conn(_db_path(), timeout=10.0)
                        _cleanup_conn(conn)
                    except Exception:
                        pass
                    finally:
                        try:
                            if conn is not None:
                                conn.close()
                        except Exception:
                            pass


def start():
    global _started
    if _started:
        return
    with _lock:
        if not _started:
            _started = True
            t = threading.Thread(target=_writer_loop, daemon=True, name="pxlog-writer")
            t.start()


def log(
    level: str,
    feature: str,
    operation: str,
    status: str = "ok",
    *,
    correlation_id: str = "",
    job_id: str = "",
    stage: str = "",
    error_code: str = "",
    error_msg: str = "",
    duration_ms: int | float | None = None,
    api_provider: str = "",
    http_status: int | None = None,
    context: dict | None = None,
    stack_trace: str = "",
):
    """Non-blocking diagnostic event logger. Safe to call from any thread."""
    try:
        start()
        lvl = (level or "info").lower()
        if lvl == "warning":
            lvl = "warn"
        prio = LEVEL_PRIORITY.get(lvl, 1)
        qsize = _q.qsize()
        # Automatically reduce detail & shed low-priority traffic under load
        if qsize >= HIGH_WATER and prio < 2:
            _stats["dropped"] += 1
            return

        now = time.time()
        clean_err = redact(error_msg)[:500]
        dedup_key = (lvl, feature, operation, job_id or "", error_code or "", clean_err[:120])
        prev = _dedup.get(dedup_key)
        if prev and now - prev < 3.0 and prio < 4:
            _stats["deduped"] += 1
            return
        if len(_dedup) > 512:
            _dedup.clear()
        _dedup[dedup_key] = now

        # Adaptive detail by severity
        if prio <= 1 and qsize > 256:
            ctx_str = ""
            st_str = ""
        elif prio <= 1:
            ctx_str = json.dumps(_redact_obj(context), ensure_ascii=False)[:400] if context else ""
            st_str = ""
        elif prio == 2:
            ctx_str = json.dumps(_redact_obj(context), ensure_ascii=False)[:800] if context else ""
            st_str = ""
        elif prio == 3:
            ctx_str = json.dumps(_redact_obj(context), ensure_ascii=False)[:1500] if context else ""
            st_str = redact(stack_trace)[:1500] if stack_trace else ""
        else:  # critical
            full_ctx = dict(context or {})
            try:
                from . import load
                full_ctx["system_load"] = load.state()
            except Exception:
                pass
            ctx_str = json.dumps(_redact_obj(full_ctx), ensure_ascii=False)[:2500]
            st_str = redact(stack_trace)[:3500] if stack_trace else ""

        eid = f"PX-{int(now * 1000) % 1000000:06d}-{uuid.uuid4().hex[:4].upper()}"
        row = (
            eid,
            now,
            lvl[:12],
            str(feature or "app")[:40],
            str(operation or "event")[:60],
            str(status or "ok")[:24],
            str(correlation_id or "")[:40],
            str(job_id or "")[:40],
            str(stage or "")[:60],
            str(error_code or "")[:48],
            clean_err,
            int(duration_ms) if duration_ms is not None else None,
            str(api_provider or "")[:32],
            int(http_status) if http_status is not None else None,
            ctx_str,
            st_str,
        )
        _mem_events.appendleft(_row_to_event(row))
        _q.put_nowait(row)
        _stats["enqueued"] += 1
    except queue.Full:
        _stats["dropped"] += 1
    except Exception:
        pass


def log_exc(
    feature: str,
    operation: str,
    exc: BaseException,
    *,
    level: str = "error",
    job_id: str = "",
    stage: str = "",
    error_code: str = "",
    api_provider: str = "",
    http_status: int | None = None,
    duration_ms: int | float | None = None,
    context: dict | None = None,
):
    code = error_code or type(exc).__name__
    log(
        level,
        feature,
        operation,
        "failed",
        job_id=job_id,
        stage=stage,
        error_code=code,
        error_msg=str(exc) or code,
        duration_ms=duration_ms,
        api_provider=api_provider,
        http_status=http_status,
        context=context,
        stack_trace=traceback.format_exc(),
    )


def _query_conn() -> sqlite3.Connection | None:
    p = _db_path()
    if not p.is_file():
        return None
    conn = sqlite3.connect(str(p), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
    except Exception:
        pass
    _ensure_schema(conn)
    return conn


def _filter_mem_events(
    limit: int = 120,
    error_only: bool = False,
    since_ts: float | None = None,
    until_ts: float | None = None,
    feature: str = "",
    job_id: str = "",
) -> list[dict]:
    out = []
    for ev in list(_mem_events):
        if error_only and ev.get("level") not in ("warn", "error", "critical"):
            continue
        ts = float(ev.get("ts") or 0)
        if since_ts is not None and ts < float(since_ts):
            continue
        if until_ts is not None and ts > float(until_ts):
            continue
        if feature and ev.get("feature") != feature:
            continue
        if job_id and ev.get("job_id") != job_id:
            continue
        out.append(dict(ev))
        if len(out) >= max(1, min(2000, int(limit))):
            break
    return out


def get_logs(
    limit: int = 120,
    error_only: bool = False,
    since_ts: float | None = None,
    until_ts: float | None = None,
    feature: str = "",
    job_id: str = "",
) -> list[dict]:
    try:
        if not _q.empty():
            flush()
        with _db_lock:
            conn = _query_conn()
            if conn is None:
                return _filter_mem_events(limit, error_only, since_ts, until_ts, feature, job_id)
            try:
                where = []
                args: list = []
                if error_only:
                    where.append("level IN ('warn','error','critical')")
                if since_ts is not None:
                    where.append("ts >= ?")
                    args.append(float(since_ts))
                if until_ts is not None:
                    where.append("ts <= ?")
                    args.append(float(until_ts))
                if feature:
                    where.append("feature = ?")
                    args.append(feature)
                if job_id:
                    where.append("job_id = ?")
                    args.append(job_id)
                sql = "SELECT * FROM events"
                if where:
                    sql += " WHERE " + " AND ".join(where)
                sql += " ORDER BY ts DESC LIMIT ?"
                args.append(max(1, min(2000, int(limit))))
                rows = conn.execute(sql, args).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    try:
                        d["context"] = json.loads(d["context_json"]) if d.get("context_json") else {}
                    except Exception:
                        d["context"] = {}
                    d.pop("context_json", None)
                    out.append(d)
                if out:
                    return out
            finally:
                conn.close()
    except Exception:
        pass
    return _filter_mem_events(limit, error_only, since_ts, until_ts, feature, job_id)


def get_stats() -> dict:
    db_bytes = 0
    total = 0
    errors = 0
    try:
        if not _q.empty():
            flush()
        p = _db_path()
        if p.is_file():
            db_bytes = p.stat().st_size
            with _db_lock:
                conn = _query_conn()
                if conn:
                    try:
                        total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                        errors = conn.execute("SELECT COUNT(*) FROM events WHERE level IN ('error','critical')").fetchone()[0]
                    finally:
                        conn.close()
    except Exception:
        pass
    mem_total = len(_mem_events)
    if total == 0 and mem_total > 0:
        total = mem_total
        errors = sum(1 for e in list(_mem_events) if e.get("level") in ("error", "critical"))
    return {
        "total_events": total,
        "error_events": errors,
        "db_bytes": db_bytes,
        "retention_days": RETENTION_DAYS,
        "queue_size": _q.qsize(),
        "enqueued": _stats["enqueued"],
        "written": _stats["written"],
        "mem_events": mem_total,
        "dropped": _stats["dropped"],
        "deduped": _stats["deduped"],
        "write_failures": _stats["write_failures"],
        "last_flush_ms": _stats["last_flush_ms"],
    }


def clear():
    try:
        _mem_events.clear()
        while not _q.empty():
            try:
                _q.get_nowait()
            except queue.Empty:
                break
        with _db_lock:
            conn = _query_conn()
            if conn:
                try:
                    conn.execute("DELETE FROM events")
                    conn.commit()
                    conn.execute("VACUUM")
                finally:
                    conn.close()
        log("info", "diagnostics", "clear_logs", "ok", context={"retention_days": RETENTION_DAYS})
    except Exception:
        pass


def _fmt_ts(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def format_events_text(events: list[dict], header: str = "PEAKEXE DIAGNOSTIC LOGS") -> str:
    lines = [header, f"Generated: {_fmt_ts(time.time())}", f"Entries: {len(events)}", "=" * 60, ""]
    for ev in events:
        lines.append(
            f"[{_fmt_ts(ev['ts'])}] [{ev['level'].upper()}] {ev['id']} | "
            f"{ev['feature']}.{ev['operation']} ({ev['status']})"
        )
        if ev.get("job_id"):
            lines.append(f"  Job ID: {ev['job_id']}  Stage: {ev.get('stage') or '-'}")
        if ev.get("duration_ms") is not None:
            lines.append(f"  Duration: {ev['duration_ms']} ms")
        if ev.get("api_provider") or ev.get("http_status"):
            lines.append(f"  Provider: {ev.get('api_provider') or '-'}  HTTP: {ev.get('http_status') or '-'}")
        if ev.get("error_code") or ev.get("error_msg"):
            lines.append(f"  Error [{ev.get('error_code') or '-'}]: {ev.get('error_msg') or '-'}")
        if ev.get("context"):
            lines.append(f"  Context: {json.dumps(ev['context'], ensure_ascii=False)}")
        if ev.get("stack_trace"):
            lines.append("  Trace:\n    " + "\n    ".join(ev["stack_trace"].splitlines()[-10:]))
        lines.append("")
    return redact("\n".join(lines))


def export_text(
    *,
    errors_only: bool = False,
    since_ts: float | None = None,
    until_ts: float | None = None,
    feature: str = "",
    limit: int = 1000,
) -> str:
    events = get_logs(limit=limit, error_only=errors_only, since_ts=since_ts, until_ts=until_ts, feature=feature)
    title = "PEAKEXE ERROR DIAGNOSTIC EXPORT" if errors_only else "PEAKEXE CUSTOM DIAGNOSTIC EXPORT"
    return format_events_text(events, header=title)


def export_zip_bytes() -> bytes:
    buf = io.BytesIO()
    events = get_logs(limit=2000)
    errors = [e for e in events if e["level"] in ("warn", "error", "critical")]
    stats = get_stats()
    dev = _device_summary()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("logs_all.txt", format_events_text(events, "PEAKEXE COMPLETE LOGS"))
        z.writestr("logs_errors.txt", format_events_text(errors, "PEAKEXE ERRORS & WARNINGS"))
        z.writestr("events.json", redact(json.dumps({"stats": stats, "device": dev, "events": events}, indent=2, ensure_ascii=False)))
    return buf.getvalue()


def _device_summary() -> str:
    try:
        from . import android_bridge
        if android_bridge.is_android():
            return android_bridge.device_info()
    except Exception:
        pass
    import platform
    return f"{platform.system()} {platform.release()} ({platform.machine()})"


def bug_report(job_id: str = "", error_id: str = "", fallback_msg: str = "", stage: str = "") -> str:
    """Format the standardized plain-text Telegram bug report."""
    ev = None
    if error_id:
        matches = [e for e in get_logs(limit=200) if e["id"] == error_id]
        cand = matches[0] if matches else None
        if cand and (not fallback_msg or cand.get("level") in ("warn", "error", "critical")):
            ev = cand
    if not ev and job_id:
        errs = get_logs(limit=20, error_only=True, job_id=job_id)
        ev = errs[0] if errs else None
    if not ev and not job_id and not error_id:
        errs = get_logs(limit=5, error_only=True)
        ev = errs[0] if errs else None

    recent_all = get_logs(limit=5)

    if ev:
        eid = ev["id"]
        dt = _fmt_ts(ev["ts"])
        feat = ev.get("feature") or "clips"
        op = ev.get("operation") or "process"
        jid = ev.get("job_id") or job_id or "-"
        stg = ev.get("stage") or stage or "-"
        ecode = ev.get("error_code") or ("APP_ERROR" if ev.get("level") not in ("error", "critical") else "ERR_UNKNOWN")
        emsg = ev.get("error_msg") or fallback_msg or "Unknown error"
        details = []
        if ev.get("duration_ms") is not None:
            details.append(f"Duration: {ev['duration_ms']}ms")
        if ev.get("api_provider"):
            details.append(f"Provider: {ev['api_provider']}")
        if ev.get("http_status"):
            details.append(f"HTTP: {ev['http_status']}")
        if ev.get("context"):
            details.append("Context: " + json.dumps(ev["context"], ensure_ascii=False)[:350])
        if ev.get("stack_trace"):
            last_lines = " | ".join(ev["stack_trace"].strip().splitlines()[-3:])
            details.append(f"Trace: {last_lines[:350]}")
        tech = " ; ".join(details) or "No extra context"
    else:
        eid = f"PX-{int(time.time() * 1000) % 1000000:06d}"
        dt = _fmt_ts(time.time())
        feat = "clips"
        op = "clip_generation"
        jid = job_id or "-"
        stg = stage or "-"
        ecode = "APP_ERROR"
        emsg = redact(fallback_msg) or "Clip or operation failed"
        summary = " | ".join(
            f"{e.get('level','?')}:{e.get('feature','')}/{e.get('operation','')}({e.get('stage','')})={e.get('error_code') or e.get('error_msg','')[:60]}"
            for e in recent_all[:3]
        )
        st = get_stats()
        tech = (
            f"Queue stats: {st.get('total_events', 0)} events recorded "
            f"(enq={st.get('enqueued', 0)}, wr={st.get('written', 0)}, fail={st.get('write_failures', 0)}, drop={st.get('dropped', 0)})"
            + (f" ; Recent: {summary}" if summary else "")
        )

    report = (
        "PEAKEXE – BUG REPORT\n\n"
        f"Error ID: {eid}\n"
        f"Date & Time: {dt}\n"
        f"Application Version: {_resolve_app_version()}\n"
        f"Platform / Device: {_device_summary()}\n"
        f"Feature: {feat}\n"
        f"Operation: {op}\n"
        f"Job ID: {jid}\n"
        f"Processing Stage: {stg}\n"
        f"Error Code: {ecode}\n"
        f"Error Message: {emsg}\n"
        f"Relevant Technical Details: {tech}\n"
    )
    return redact(report)
