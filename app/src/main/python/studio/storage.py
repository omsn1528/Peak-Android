"""Where PeakCut keeps everything: one folder, which the owner can see, open and move.

Everything PeakCut makes or downloads lives in one folder: the videos, the clips, the recordings, the list of
creators, the database and the speech model. By default that is the "data" folder inside PeakCut's own folder.
It can be moved (to a bigger drive, for instance) from Settings, Storage: the choice is written to storage.json,
and the next time PeakCut starts it moves what is there and carries on from the new place (see config.py; nothing
is moved while PeakCut is running, when files are open)."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, load

_used = {"at": 0.0, "bytes": 0}
_restore_lock = threading.Lock()


def _size(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def used_bytes() -> int:
    """How much PeakCut's folder holds. Added up at most once a minute."""
    if time.time() - _used["at"] > 60:
        _used.update(at=time.time(), bytes=_size(config.DATA_DIR))
    return _used["bytes"]


def drive_of(path: Path) -> str:
    p = Path(path).resolve()
    return p.drive or p.anchor or str(p)


def full_message() -> str:
    """What to tell someone when there is no room for a new video: which drive, how much is left, what to do."""
    try:
        free = shutil_free(config.DATA_DIR)
    except OSError:
        free = 0.0
    return (f"The drive PeakCut saves to ({drive_of(config.DATA_DIR)}) is almost full: {free:.1f} GB free, and PeakCut needs "
            f"at least {load.MIN_FREE_DISK_GB:g} GB to make clips safely. Free up some space on that drive, or move "
            f"PeakCut's folder to a bigger drive in Settings, Storage.")


def shutil_free(path: Path) -> float:
    import shutil
    return shutil.disk_usage(path).free / 1e9


def pending() -> str:
    """A new folder that was chosen and takes effect at the next start, or ""."""
    try:
        d = json.loads(config.STORAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    p = str(d.get("path") or "")
    return p if p and Path(p).resolve() != config.DATA_DIR.resolve() else ""


def info(local: bool) -> dict:
    import shutil
    try:
        u = shutil.disk_usage(config.DATA_DIR)
        free, total = u.free / 1e9, u.total / 1e9
    except OSError:
        free, total = 0.0, 0.0
    return {"path": str(config.DATA_DIR.resolve()), "drive": drive_of(config.DATA_DIR), "free_gb": round(free, 1),
            "total_gb": round(total, 1), "used_gb": round(used_bytes() / 1e9, 2), "min_free_gb": load.MIN_FREE_DISK_GB,
            "full": free < load.MIN_FREE_DISK_GB, "fixed": config.DATA_FROM == "env", "pending": pending(),
            "local": False if os.environ.get("PEAKCUT_ANDROID") == "1" else bool(local)}


def open_folder():
    """Show PeakExe's folder in the file manager (desktop only)."""
    if os.environ.get("PEAKCUT_ANDROID") == "1":
        return
    p = str(config.DATA_DIR.resolve())
    if sys.platform == "win32":
        os.startfile(p)                                   # noqa: S606 - the owner's own folder, on their own computer
    elif sys.platform == "darwin":
        subprocess.Popen(["open", p])
    else:
        subprocess.Popen(["xdg-open", p])


_PICK = ("import tkinter as tk\nfrom tkinter import filedialog\nr = tk.Tk()\nr.withdraw()\nr.attributes('-topmost', True)\n"
         "print(filedialog.askdirectory(title='Choose where PeakCut keeps its videos and clips') or '')\n")


def pick_folder() -> str:
    """The computer's own "choose a folder" window. Returns the folder, or "" if it was closed or cannot be shown."""
    try:
        r = subprocess.run([sys.executable, "-c", _PICK], capture_output=True, text=True, timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    out = (r.stdout or "").strip().splitlines()
    return str(Path(out[-1])) if r.returncode == 0 and out and out[-1].strip() else ""


def change(path: str, move: bool = True) -> dict:
    """Choose a new folder. It is checked now (it can be made, written to, and has room) and used from the next
    start; with `move`, what is in the current folder is moved there then."""
    if config.DATA_FROM == "env":
        raise ValueError("The folder is set with PEAKCUT_DATA in the .env file. Change it there, or remove that line to choose it here.")
    raw = str(path or "").strip().strip('"')
    if not raw:
        raise ValueError("Choose a folder.")
    new = Path(os.path.expanduser(raw))
    if not new.is_absolute():
        raise ValueError("Give the whole path of the folder, for example D:\\PeakCut.")
    new, old = new.resolve(), config.DATA_DIR.resolve()
    if new == old:
        raise ValueError("That is the folder PeakCut already uses.")
    if old in new.parents or new in old.parents:
        raise ValueError("Choose a folder that is not inside PeakCut's current folder (or the other way round).")
    try:
        new.mkdir(parents=True, exist_ok=True)
        probe = new / ".peakcut-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        raise ValueError("PeakCut can't write to that folder. Choose another one, or check the drive is connected.")
    need = used_bytes() / 1e9 if move and drive_of(new) != drive_of(old) else 0.0
    if shutil_free(new) < need + load.MIN_FREE_DISK_GB:
        raise ValueError(f"There isn't enough room there: {shutil_free(new):.1f} GB free, and PeakCut needs about "
                         f"{need + load.MIN_FREE_DISK_GB:.1f} GB.")
    data = {"path": str(new)}
    if move:
        data["move_from"] = str(old)
    tmp = config.STORAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(config.STORAGE_FILE)
    return {"path": str(new), "move": bool(move)}


def cancel_change():
    """Forget a chosen folder that has not taken effect yet."""
    if pending():
        if config.DATA_FROM == "chosen":
            config.STORAGE_FILE.write_text(json.dumps({"path": str(config.DATA_DIR.resolve())}, indent=1), encoding="utf-8")
        else:
            config.STORAGE_FILE.unlink(missing_ok=True)


# ---------------------------------------------------------------- backup / restore (upgrade & downgrade safe)
_BACKUP_ROOT_JSON = {
    "ai.json",
    "apps.json",
    "posts.json",
    "creators.json",
    "profiles.json",
    "templates.json",
    "zernio.json",
    "accounts.json",
    "settings.json",
    "storage.json",
    "auto_style.json",
    "scheduler.json",
    "keep.json",
    "vocabulary.json",
}
_BACKUP_DB_EXTS = {".db", ".sqlite", ".sqlite3"}
_SKIP_DIRS = {"jobs", "clips", "videos", "live", "uploads", "tmp", "cache", "backups", "models", "fonts", "certs"}
_SKIP_SUFFIXES = (".tmp", ".part", ".lock", ".bak", "-wal", "-shm", "-journal")
_MAX_BACKUP_BYTES = 50 * 1024 * 1024
_MAX_RESTORE_TOTAL_BYTES = 50 * 1024 * 1024
_MAX_RESTORE_FILES = 500
_MAX_ZIP_RATIO = 100
_STREAM_CHUNK = 64 * 1024


class BackupTooLargeError(ValueError):
    """Raised when a backup ZIP or its expanded content exceeds safety limits."""


def _is_safe_zip_member(raw_name: str) -> bool:
    """Reject absolute paths, backslashes, drive letters, colons, traversal, null bytes, and control chars."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name or ":" in raw_name:
        return False
    if any(ord(ch) < 32 for ch in raw_name):
        return False
    if raw_name.startswith("/"):
        return False
    parts = raw_name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return True


def _is_safe_rel(rel: str) -> bool:
    if not _is_safe_zip_member(rel):
        return False
    low = rel.lower()
    if low.endswith(_SKIP_SUFFIXES):
        return False
    parts = rel.split("/")
    if len(parts) == 1:
        name = parts[0]
        return name in _BACKUP_ROOT_JSON or Path(name).suffix.lower() in _BACKUP_DB_EXTS
    if parts[0] == "users":
        if len(parts) in (3, 4):
            return Path(parts[-1]).suffix.lower() == ".json"
        if len(parts) == 5 and parts[2] == "creators" and parts[4] == "creator.json":
            return True
    return False


def _validate_sqlite_file(path: Path) -> bool:
    import sqlite3
    from urllib.parse import quote
    try:
        with path.open("rb") as f:
            header = f.read(16)
        if header != b"SQLite format 3\x00":
            return False
        uri = f"file:{quote(path.as_posix(), safe='/')}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            return bool(row and str(row[0]).lower() == "ok")
        finally:
            conn.close()
    except Exception:
        return False


def _snapshot_sqlite_to_file(src: Path, dst: Path) -> None:
    """Take a consistent online SQLite snapshot (includes WAL pages) into dst."""
    import sqlite3
    from urllib.parse import quote
    dst.parent.mkdir(parents=True, exist_ok=True)
    uri = f"file:{quote(src.as_posix(), safe='/')}?mode=ro"
    sconn = sqlite3.connect(uri, uri=True, timeout=15)
    try:
        dconn = sqlite3.connect(str(dst), timeout=15)
        try:
            sconn.backup(dconn)
        finally:
            dconn.close()
    finally:
        sconn.close()


def _is_temp_name(name: str) -> bool:
    low = name.lower()
    return low.endswith(_SKIP_SUFFIXES) or low.startswith((".", "~$"))


def _read_zip_member_to_file(zf, info, dest: Path, remaining: int) -> int:
    """Stream-extract a ZIP member to dest while enforcing actual decompressed byte limit."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with zf.open(info, "r") as src, dest.open("wb") as out:
        while True:
            chunk = src.read(_STREAM_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > remaining:
                raise BackupTooLargeError("Expanded backup exceeds 50 MB safety limit.")
            out.write(chunk)
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return written


def make_backup_zip() -> tuple[bytes, str]:
    """Create an in-memory ZIP backup of config, DB, accounts, posts, creators, and profiles."""
    import io
    import shutil
    import tempfile
    import zipfile
    data_dir = config.DATA_DIR.resolve()
    buf = io.BytesIO()
    included: list[str] = []
    skipped_large: list[str] = []
    total_raw = 0
    snap_dir: Path | None = None
    try:
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if data_dir.is_dir():
                for p in sorted(data_dir.iterdir()):
                    try:
                        if not p.is_file() or p.is_symlink() or _is_temp_name(p.name):
                            continue
                        rel = p.name
                        if not _is_safe_rel(rel):
                            continue
                        sz = p.stat().st_size
                        if sz > _MAX_BACKUP_BYTES or total_raw + sz > _MAX_BACKUP_BYTES:
                            skipped_large.append(rel)
                            continue
                        if p.suffix.lower() in _BACKUP_DB_EXTS:
                            if snap_dir is None:
                                snap_dir = Path(tempfile.mkdtemp(prefix="peakexe-bk-")).resolve()
                            snap = snap_dir / p.name
                            try:
                                _snapshot_sqlite_to_file(p, snap)
                                src_for_zip = snap
                                sz = snap.stat().st_size
                            except Exception:
                                src_for_zip = p
                            if sz > _MAX_BACKUP_BYTES or total_raw + sz > _MAX_BACKUP_BYTES:
                                skipped_large.append(rel)
                                continue
                            zf.write(src_for_zip, arcname=rel)
                        else:
                            zf.write(p, arcname=rel)
                        included.append(rel)
                        total_raw += sz
                    except OSError:
                        continue
            users_dir = data_dir / "users"
            if users_dir.is_dir() and not users_dir.is_symlink():
                for root, dirs, files in os.walk(users_dir):
                    dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
                    for fn in sorted(files):
                        if _is_temp_name(fn):
                            continue
                        fp = Path(root) / fn
                        try:
                            if not fp.is_file() or fp.is_symlink():
                                continue
                            rel = fp.resolve().relative_to(data_dir).as_posix()
                            if not _is_safe_rel(rel):
                                continue
                            sz = fp.stat().st_size
                            if sz > _MAX_BACKUP_BYTES or total_raw + sz > _MAX_BACKUP_BYTES:
                                skipped_large.append(rel)
                                continue
                            zf.write(fp, arcname=rel)
                            included.append(rel)
                            total_raw += sz
                        except (OSError, ValueError):
                            continue
            manifest = {
                "app": "PeakExe",
                "format": 1,
                "version": str(getattr(config, "RELEASE", "") or ""),
                "created_at": time.time(),
                "file_count": len(included),
                "files": included,
            }
            if skipped_large:
                manifest["skipped_large"] = skipped_large
            zf.writestr("_manifest.json", json.dumps(manifest, indent=1))
    finally:
        if snap_dir is not None:
            shutil.rmtree(snap_dir, ignore_errors=True)
    ts = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    return buf.getvalue(), f"peakexe-backup-{ts}.zip"


def invalidate_caches() -> None:
    """Clear all in-memory caches whose backing files or DB tables may change after a restore."""
    import sys

    _used["at"] = 0.0
    _used["bytes"] = 0

    try:
        config._kept.clear()
    except Exception:
        pass

    pkg = __package__ or "studio"

    def _mod(name: str):
        return sys.modules.get(f"{pkg}.{name}")

    _ai = _mod("ai")
    if _ai is not None:
        try:
            if hasattr(_ai, "_saved"):
                _ai._saved.update(at=None, data={})
            if hasattr(_ai, "reset_failover_state"):
                _ai.reset_failover_state()
            if hasattr(_ai, "problem") and isinstance(_ai.problem, dict):
                _ai.problem.update(at=0.0, text="")
        except Exception:
            pass

    _usage = _mod("usage")
    if _usage is not None:
        try:
            if hasattr(_usage, "forget_all"):
                _usage.forget_all()
            elif hasattr(_usage, "_brief"):
                _usage._brief.clear()
        except Exception:
            pass

    _accounts = _mod("accounts")
    if _accounts is not None:
        try:
            if hasattr(_accounts, "_apps_seen"):
                _accounts._apps_seen.update(at=None, data={})
        except Exception:
            pass

    _creators = _mod("creators")
    if _creators is not None:
        try:
            if hasattr(_creators, "_mem"):
                _creators._mem.clear()
            if hasattr(_creators, "_lib_mem"):
                _creators._lib_mem.clear()
        except Exception:
            pass

    _templates = _mod("templates")
    if _templates is not None:
        try:
            if hasattr(_templates, "_mem"):
                _templates._mem.clear()
        except Exception:
            pass

    _posting = _mod("posting")
    if _posting is not None:
        try:
            with _posting._lock:
                _posting._posts = []
                _posting._loaded = False
        except Exception:
            pass

    _subtitles = _mod("subtitles")
    if _subtitles is not None:
        try:
            _subtitles._cached_vocab = None
            _subtitles._cached_mtime = 0.0
        except Exception:
            pass

    _notices = _mod("notices")
    if _notices is not None:
        try:
            if hasattr(_notices, "_unread"):
                _notices._unread.clear()
        except Exception:
            pass

    _admin = _mod("admin")
    if _admin is not None:
        try:
            if hasattr(_admin, "_rows_cache"):
                _admin._rows_cache.update(t=0.0, users=[])
        except Exception:
            pass

    _zernio = _mod("zernio")
    if _zernio is not None:
        try:
            if hasattr(_zernio, "_looked"):
                _zernio._looked.clear()
        except Exception:
            pass

    _auth = _mod("auth")
    if _auth is not None:
        try:
            _auth._local = None
            if hasattr(_auth, "_verified"):
                _auth._verified.clear()
            if hasattr(_auth, "_photos"):
                _auth._photos.clear()
            if hasattr(_auth, "_seen"):
                _auth._seen.clear()
        except Exception:
            pass

    _server = _mod("server")
    if _server is not None:
        try:
            if hasattr(_server, "_disk"):
                _server._disk.clear()
        except Exception:
            pass

    _ctx = _mod("ctx")
    if _ctx is not None:
        try:
            if hasattr(_ctx, "_ver"):
                for u in list(_ctx._ver.keys()):
                    _ctx._ver[u] += 1
            if hasattr(_ctx, "bump"):
                _ctx.bump()
        except Exception:
            pass


def _copy_file_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with src.open("rb") as fsrc, tmp.open("wb") as fdst:
            while True:
                chunk = fsrc.read(_STREAM_CHUNK)
                if not chunk:
                    break
                fdst.write(chunk)
            fdst.flush()
            try:
                os.fsync(fdst.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def restore_backup_zip(raw_bytes: bytes) -> dict:
    """Validate and atomically restore a backup ZIP with staging, pre-restore backup, and rollback."""
    import io
    import shutil
    import tempfile
    import zipfile

    if not raw_bytes:
        raise ValueError("Empty backup file.")
    if len(raw_bytes) > _MAX_BACKUP_BYTES:
        raise BackupTooLargeError("Backup ZIP is too large (max 50 MB).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError):
        raise ValueError("Invalid or corrupted ZIP backup file.")

    data_dir = config.DATA_DIR.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    stage_parent = data_dir / "tmp"
    stage_parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix="peakexe-restore-", dir=str(stage_parent))).resolve()

    try:
        staged: list[tuple[str, Path]] = []
        skipped: list[str] = []
        seen_paths: set[str] = set()
        total_out = 0

        with zf:
            infos = zf.infolist()
            if not infos:
                raise ValueError("Backup ZIP is empty.")
            if len(infos) > _MAX_RESTORE_FILES:
                raise ValueError(f"Backup ZIP contains too many entries (max {_MAX_RESTORE_FILES}).")

            for info in infos:
                raw_name = info.filename
                if info.is_dir():
                    # Still guard directory entry names against zip-slip / backslashes / drive letters.
                    trimmed = raw_name.rstrip("/")
                    if trimmed and not _is_safe_zip_member(trimmed):
                        raise ValueError(f"Unsafe path in backup: {raw_name}")
                    continue

                # Reject encrypted entries.
                if info.flag_bits & 0x1:
                    raise ValueError(f"Encrypted ZIP entries are not supported: {raw_name}")

                # Reject symlinks and special Unix file types (FIFO, sockets, devices).
                mode_type = (info.external_attr >> 16) & 0o170000
                if mode_type == 0o120000:
                    raise ValueError(f"Refusing symlink inside backup: {raw_name}")
                if mode_type not in (0, 0o100000):
                    raise ValueError(f"Refusing special file inside backup: {raw_name}")

                if not _is_safe_zip_member(raw_name):
                    raise ValueError(f"Unsafe path in backup: {raw_name}")

                if raw_name in seen_paths:
                    raise ValueError(f"Duplicate file entry in backup: {raw_name}")
                seen_paths.add(raw_name)

                # Early header-based zip-bomb check.
                hdr_size = int(info.file_size or 0)
                comp_size = max(1, int(info.compress_size or 0))
                if hdr_size > _MAX_RESTORE_TOTAL_BYTES:
                    raise BackupTooLargeError("Expanded backup exceeds 50 MB safety limit.")
                if hdr_size > 1024 * 1024 and (hdr_size / comp_size) > _MAX_ZIP_RATIO:
                    raise BackupTooLargeError(f"Suspicious compression ratio in backup entry '{raw_name}'.")

                if raw_name == "_manifest.json":
                    m_dest = staging_dir / "_manifest.json"
                    _read_zip_member_to_file(zf, info, m_dest, 1024 * 1024)
                    try:
                        manifest = json.loads(m_dest.read_text(encoding="utf-8"))
                    except (UnicodeDecodeError, ValueError, OSError) as e:
                        raise ValueError(f"Invalid manifest in backup: {e}")
                    if not isinstance(manifest, dict):
                        raise ValueError("Invalid manifest structure in backup.")
                    continue

                if not _is_safe_rel(raw_name):
                    skipped.append(raw_name)
                    continue

                remaining = _MAX_RESTORE_TOTAL_BYTES - total_out
                if remaining <= 0:
                    raise BackupTooLargeError("Expanded backup exceeds 50 MB safety limit.")

                staged_path = (staging_dir / raw_name).resolve()
                if staging_dir not in staged_path.parents:
                    raise ValueError(f"Unsafe staged path in backup: {raw_name}")

                try:
                    written = _read_zip_member_to_file(zf, info, staged_path, remaining)
                except (zipfile.BadZipFile, RuntimeError, zlib_error()) as e:
                    raise ValueError(f"Corrupted entry in backup '{raw_name}': {e}")
                total_out += written

                ext = staged_path.suffix.lower()
                if ext == ".json":
                    try:
                        parsed = json.loads(staged_path.read_text(encoding="utf-8"))
                    except (UnicodeDecodeError, ValueError, OSError) as e:
                        raise ValueError(f"Invalid JSON in backup file '{raw_name}': {e}")
                    if not isinstance(parsed, (dict, list)):
                        raise ValueError(f"Unexpected JSON root in '{raw_name}'.")
                elif ext in _BACKUP_DB_EXTS:
                    if not _validate_sqlite_file(staged_path):
                        raise ValueError(f"Corrupt SQLite database in backup file '{raw_name}'.")
                else:
                    staged_path.unlink(missing_ok=True)
                    skipped.append(raw_name)
                    continue

                staged.append((raw_name, staged_path))

        if not staged:
            raise ValueError("No valid PeakExe config or database files found in backup.")

        # Phase 2: Back up current state strictly before modifying anything.
        ts = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        safety_dir = (data_dir / "backups" / f"pre-restore-{ts}").resolve()
        safety_dir.mkdir(parents=True, exist_ok=True)

        backup_records: list[tuple[str, Path, Path | None, list[tuple[Path, Path]]]] = []
        for rel, _staged_path in staged:
            target = (data_dir / rel).resolve()
            if data_dir not in target.parents:
                raise ValueError(f"Unsafe destination path: {rel}")
            if target.exists() and (target.is_symlink() or not target.is_file()):
                raise ValueError(f"Cannot overwrite non-regular file at '{rel}'.")
            bk_path: Path | None = None
            if target.is_file():
                bk_path = (safety_dir / rel).resolve()
                _copy_file_atomic(target, bk_path)
            sidecar_backups: list[tuple[Path, Path]] = []
            if target.suffix.lower() in _BACKUP_DB_EXTS:
                for sidecar in ("-wal", "-shm", "-journal"):
                    sc_path = target.with_name(target.name + sidecar)
                    if sc_path.is_file() and not sc_path.is_symlink():
                        bk_sc = (safety_dir / (rel + sidecar)).resolve()
                        _copy_file_atomic(sc_path, bk_sc)
                        sidecar_backups.append((sc_path, bk_sc))
            backup_records.append((rel, target, bk_path, sidecar_backups))

        # Phase 3: Swap staged files into live location with automatic rollback on any failure.
        if not _restore_lock.acquire(timeout=10):
            raise RuntimeError("Another restore is already in progress. Please wait a moment and try again.")
        try:
            db_files = [rel for rel, _ in staged if Path(rel).suffix.lower() in _BACKUP_DB_EXTS]
            if db_files:
                try:
                    from . import db as _db
                    _db.engine.dispose()
                except Exception:
                    pass

            applied: list[tuple[Path, Path | None, list[tuple[Path, Path]]]] = []
            restored: list[str] = []
            try:
                for (rel, staged_path), (_b_rel, target, bk_path, sidecar_backups) in zip(staged, backup_records):
                    applied.append((target, bk_path, sidecar_backups))
                    if target.suffix.lower() in _BACKUP_DB_EXTS:
                        for sidecar in ("-wal", "-shm", "-journal"):
                            target.with_name(target.name + sidecar).unlink(missing_ok=True)
                    _copy_file_atomic(staged_path, target)
                    restored.append(rel)
            except Exception as swap_err:
                # Roll back every touched file to its pre-restore state.
                for target, bk_path, sidecar_backups in reversed(applied):
                    try:
                        if bk_path is not None and bk_path.is_file():
                            _copy_file_atomic(bk_path, target)
                        else:
                            target.unlink(missing_ok=True)
                        for sc_path, bk_sc in sidecar_backups:
                            if bk_sc.is_file():
                                _copy_file_atomic(bk_sc, sc_path)
                    except OSError:
                        pass
                if db_files:
                    try:
                        from . import db as _db
                        _db.engine.dispose()
                    except Exception:
                        pass
                raise RuntimeError(
                    f"Restore failed and previous data was rolled back: {swap_err}"
                ) from swap_err

            # Invalidate all in-memory caches and re-run forward-safe DB schema init on restored SQLite files.
            invalidate_caches()
            if db_files:
                try:
                    from . import db as _db
                    _db.engine.dispose()
                    _db.init()
                except Exception:
                    pass
                invalidate_caches()
        finally:
            _restore_lock.release()

        return {
            "ok": True,
            "restored": restored,
            "skipped": skipped,
            "backup": str(safety_dir.name),
            "restart_required": True,
            "message": "Backup restored. Please close and reopen PeakExe to reload all data cleanly.",
        }
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def zlib_error():
    import zlib
    return zlib.error
