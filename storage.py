"""Database-agnostic staff storage adapters.

Phase 1A keeps this module UI-agnostic so a future Supabase implementation can
be swapped in without touching the app layer.
"""

from __future__ import annotations

import abc
import copy
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


STAFF_LOGINS_HEADERS = [
    "staff_id",
    "username",
    "full_name",
    "pin_hash",
    "must_change_pin",
    "role",
    "assigned_classes",
    "assigned_subjects",
    "read_all_classes",
    "status",
    "created_at",
]

EXAM_LOCKS_HEADERS = ["academic_year", "exam_name", "locked", "updated_by", "updated_at"]

STAFF_ATTENDANCE_HEADERS = [
    "date",
    "staff_id",
    "staff_name",
    "in_time",
    "out_time",
    "source_files",
    "uploaded_by",
    "updated_at",
    "notes",
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _serialize_list(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    return str(value)


class StorageRepository(abc.ABC):
    @abc.abstractmethod
    def load_staff_logins(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abc.abstractmethod
    def save_staff_member(self, staff_member: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abc.abstractmethod
    def update_staff_member(self, staff_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abc.abstractmethod
    def load_locked_exams(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abc.abstractmethod
    def set_exam_locked(self, academic_year: str, exam_name: str, locked: bool, updated_by: str) -> dict[str, Any]:
        raise NotImplementedError

    @abc.abstractmethod
    def load_staff_attendance(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abc.abstractmethod
    def upsert_staff_attendance(self, records: list[dict[str, Any]]) -> int:
        raise NotImplementedError


def _merge_attendance_row(existing: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    row = {key: "" for key in STAFF_ATTENDANCE_HEADERS}
    if existing:
        row.update({k: existing.get(k, "") for k in STAFF_ATTENDANCE_HEADERS})
    row["date"] = str(incoming.get("date") or row.get("date") or "").strip()
    row["staff_id"] = str(incoming.get("staff_id") or row.get("staff_id") or "").strip().upper()
    new_name = str(incoming.get("staff_name") or "").strip()
    if new_name:
        row["staff_name"] = new_name
    elif not row.get("staff_name"):
        row["staff_name"] = row["staff_id"]
    in_cands = [t for t in (str(row.get("in_time") or "").strip(), str(incoming.get("in_time") or "").strip()) if t]
    out_cands = [t for t in (str(row.get("out_time") or "").strip(), str(incoming.get("out_time") or "").strip()) if t]
    row["in_time"] = min(in_cands) if in_cands else ""
    row["out_time"] = max(out_cands) if out_cands else ""
    sources = [s.strip() for s in f"{row.get('source_files', '')}, {incoming.get('source_files', '')}".split(",") if s.strip()]
    row["source_files"] = ", ".join(dict.fromkeys(sources))
    if incoming.get("uploaded_by"):
        row["uploaded_by"] = str(incoming["uploaded_by"]).strip()
    if incoming.get("notes"):
        row["notes"] = str(incoming["notes"]).strip()
    row["updated_at"] = _now_iso()
    return row


@dataclass
class InMemoryStorage(StorageRepository):
    staff_logins: list[dict[str, Any]] | None = None
    exam_locks: list[dict[str, Any]] | None = None
    staff_attendance: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        self.staff_logins = list(self.staff_logins or [])
        self.exam_locks = list(self.exam_locks or [])
        self.staff_attendance = list(self.staff_attendance or [])

    def load_staff_logins(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.staff_logins)

    def save_staff_member(self, staff_member: dict[str, Any]) -> dict[str, Any]:
        record = _coerce_staff_member(staff_member)
        self.staff_logins.append(record)
        return copy.deepcopy(record)

    def update_staff_member(self, staff_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        for index, record in enumerate(self.staff_logins):
            if str(record.get("staff_id")) == str(staff_id):
                merged = {**record, **updates}
                merged = _coerce_staff_member(merged, preserve_created_at=True)
                self.staff_logins[index] = merged
                return copy.deepcopy(merged)
        raise KeyError(f"Unknown staff_id: {staff_id}")

    def load_locked_exams(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.exam_locks)

    def set_exam_locked(self, academic_year: str, exam_name: str, locked: bool, updated_by: str) -> dict[str, Any]:
        record = {
            "academic_year": str(academic_year).strip(),
            "exam_name": str(exam_name).strip(),
            "locked": bool(locked),
            "updated_by": str(updated_by).strip(),
            "updated_at": _now_iso(),
        }
        for index, existing in enumerate(self.exam_locks):
            if str(existing.get("academic_year")) == record["academic_year"] and str(existing.get("exam_name")) == record["exam_name"]:
                self.exam_locks[index] = record
                return copy.deepcopy(record)
        self.exam_locks.append(record)
        return copy.deepcopy(record)

    def load_staff_attendance(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.staff_attendance)

    def upsert_staff_attendance(self, records: list[dict[str, Any]]) -> int:
        by_key = {(str(r.get("date", "")).strip(), str(r.get("staff_id", "")).strip().upper()): r for r in self.staff_attendance}
        for incoming in records:
            key = (str(incoming.get("date", "")).strip(), str(incoming.get("staff_id", "")).strip().upper())
            if not key[0] or not key[1]:
                continue
            by_key[key] = _merge_attendance_row(by_key.get(key), incoming)
        self.staff_attendance = sorted(by_key.values(), key=lambda r: (r["date"], r["staff_id"]))
        return len(records)


def _coerce_staff_member(staff_member: dict[str, Any], *, preserve_created_at: bool = False) -> dict[str, Any]:
    record = {key: "" for key in STAFF_LOGINS_HEADERS}
    record.update({k: v for k, v in staff_member.items() if k in STAFF_LOGINS_HEADERS})
    if not record.get("staff_id"):
        record["staff_id"] = str(staff_member.get("staff_id") or staff_member.get("username") or "").strip()
    record["username"] = str(record.get("username") or "").strip().lower()
    record["full_name"] = str(record.get("full_name") or "").strip()
    record["pin_hash"] = str(record.get("pin_hash") or "").strip()
    record["must_change_pin"] = _normalize_bool(record.get("must_change_pin", True))
    record["role"] = str(record.get("role") or "staff").strip()
    record["assigned_classes"] = _serialize_list(record.get("assigned_classes"))
    record["assigned_subjects"] = _serialize_list(record.get("assigned_subjects"))
    record["read_all_classes"] = _normalize_bool(record.get("read_all_classes"))
    record["status"] = str(record.get("status") or "Active").strip() or "Active"
    if not preserve_created_at or not record.get("created_at"):
        record["created_at"] = str(record.get("created_at") or _now_iso())
    return record


def _backend_name() -> str:
    return os.getenv("DATA_BACKEND") or os.getenv("STORAGE_BACKEND") or "gsheets"


_CACHE_TTL_SECONDS = 60.0
_REPO_CACHE: dict[tuple[str, str], "GoogleSheetsAdapter"] = {}


def _is_quota_error(error: Exception) -> bool:
    text = str(error).lower()
    return "429" in text or "quota exceeded" in text or "rate limit" in text


def _retry_429(fn, *args, **kwargs):
    import time as _time

    delay = 1.0
    for attempt in range(4):
        try:
            return fn(*args, **kwargs)
        except Exception as error:
            if not _is_quota_error(error) or attempt == 3:
                raise
            _time.sleep(delay)
            delay *= 2


class GoogleSheetsAdapter(StorageRepository):
    def __init__(self, config: dict[str, Any] | None = None):
        self.config = config or {}
        self._staff_cache: list[dict[str, Any]] | None = None
        self._staff_cache_at: float = 0.0
        self._exam_locks_cache: list[dict[str, Any]] | None = None
        self._exam_locks_cache_at: float = 0.0
        self._attendance_cache: list[dict[str, Any]] | None = None
        self._attendance_cache_at: float = 0.0
        self._book_cache = None
        self._worksheet = None
        self._exam_locks_ws = None
        self._attendance_ws = None

    @property
    def label(self) -> str:
        return "Google Sheets"

    def _book(self):
        if self._book_cache is not None:
            return self._book_cache
        import gspread

        key = self.config.get("GOOGLE_SERVICE_ACCOUNT_JSON") or self.config.get("gcp_service_account")
        creds = key
        if hasattr(creds, "read"):
            creds = creds.read()
        if not creds:
            raise ValueError("Google Sheets credentials are required")
        if hasattr(creds, "decode"):
            creds = creds.decode("utf-8")
        info = dict(creds) if hasattr(creds, "items") else __import__("json").loads(creds)
        client = gspread.service_account_from_dict(info)
        self._book_cache = _retry_429(client.open_by_key, self.config["SHEET_ID"])
        return self._book_cache

    def _staff_sheet(self):
        if self._worksheet is not None:
            return self._worksheet
        book = self._book()
        try:
            sheet = _retry_429(book.worksheet, "Staff_Logins")
        except Exception as error:
            if _is_quota_error(error):
                raise
            sheet = _retry_429(book.add_worksheet, title="Staff_Logins", rows=1000, cols=len(STAFF_LOGINS_HEADERS))
            _retry_429(sheet.update, "A1", [STAFF_LOGINS_HEADERS])
        self._worksheet = sheet
        return sheet

    def _exam_locks_sheet(self):
        if self._exam_locks_ws is not None:
            return self._exam_locks_ws
        book = self._book()
        try:
            sheet = _retry_429(book.worksheet, "Exam_Locks")
        except Exception as error:
            if _is_quota_error(error):
                raise
            sheet = _retry_429(book.add_worksheet, title="Exam_Locks", rows=1000, cols=len(EXAM_LOCKS_HEADERS))
            _retry_429(sheet.update, "A1", [EXAM_LOCKS_HEADERS])
        self._exam_locks_ws = sheet
        return sheet

    def load_staff_logins(self) -> list[dict[str, Any]]:
        import time as _time

        now = _time.monotonic()
        if self._staff_cache is not None and (now - self._staff_cache_at) < _CACHE_TTL_SECONDS:
            return copy.deepcopy(self._staff_cache)
        rows = _retry_429(self._staff_sheet().get_all_records, default_blank="")
        self._staff_cache = [_coerce_staff_member(row, preserve_created_at=True) for row in rows]
        self._staff_cache_at = now
        return copy.deepcopy(self._staff_cache)

    def save_staff_member(self, staff_member: dict[str, Any]) -> dict[str, Any]:
        record = _coerce_staff_member(staff_member)
        rows = self.load_staff_logins()
        rows.append(record)
        _retry_429(
            self._staff_sheet().update,
            "A1",
            [STAFF_LOGINS_HEADERS, *[[row.get(column, "") for column in STAFF_LOGINS_HEADERS] for row in rows]],
        )
        self._staff_cache = None
        self._staff_cache_at = 0.0
        return copy.deepcopy(record)

    def update_staff_member(self, staff_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        rows = self.load_staff_logins()
        for index, record in enumerate(rows):
            if str(record.get("staff_id")) == str(staff_id):
                merged = _coerce_staff_member({**record, **updates}, preserve_created_at=True)
                rows[index] = merged
                _retry_429(
                    self._staff_sheet().update,
                    "A1",
                    [STAFF_LOGINS_HEADERS, *[[row.get(column, "") for column in STAFF_LOGINS_HEADERS] for row in rows]],
                )
                self._staff_cache = None
                self._staff_cache_at = 0.0
                return copy.deepcopy(merged)
        raise KeyError(f"Unknown staff_id: {staff_id}")

    def load_locked_exams(self) -> list[dict[str, Any]]:
        import time as _time

        now = _time.monotonic()
        if self._exam_locks_cache is not None and (now - self._exam_locks_cache_at) < _CACHE_TTL_SECONDS:
            return copy.deepcopy(self._exam_locks_cache)
        rows = _retry_429(self._exam_locks_sheet().get_all_records, default_blank="")
        self._exam_locks_cache = [
            {"academic_year": str(row.get("academic_year", "")).strip(), "exam_name": str(row.get("exam_name", "")).strip(),
             "locked": _normalize_bool(row.get("locked")), "updated_by": str(row.get("updated_by", "")).strip(),
             "updated_at": str(row.get("updated_at", "")).strip()}
            for row in rows
        ]
        self._exam_locks_cache_at = now
        return copy.deepcopy(self._exam_locks_cache)

    def set_exam_locked(self, academic_year: str, exam_name: str, locked: bool, updated_by: str) -> dict[str, Any]:
        sheet = self._exam_locks_sheet()
        rows = self.load_locked_exams()
        record = {
            "academic_year": str(academic_year).strip(),
            "exam_name": str(exam_name).strip(),
            "locked": bool(locked),
            "updated_by": str(updated_by).strip(),
            "updated_at": _now_iso(),
        }
        for index, existing in enumerate(rows):
            if existing["academic_year"] == record["academic_year"] and existing["exam_name"] == record["exam_name"]:
                rows[index] = record
                break
        else:
            rows.append(record)
        _retry_429(
            sheet.update,
            "A1",
            [EXAM_LOCKS_HEADERS, *[[row.get(column, "") for column in EXAM_LOCKS_HEADERS] for row in rows]],
        )
        self._exam_locks_cache = None
        self._exam_locks_cache_at = 0.0
        return copy.deepcopy(record)

    def _attendance_sheet(self):
        if self._attendance_ws is not None:
            return self._attendance_ws
        book = self._book()
        try:
            sheet = _retry_429(book.worksheet, "Staff_Attendance")
        except Exception as error:
            if _is_quota_error(error):
                raise
            sheet = _retry_429(book.add_worksheet, title="Staff_Attendance", rows=5000, cols=len(STAFF_ATTENDANCE_HEADERS))
            _retry_429(sheet.update, "A1", [STAFF_ATTENDANCE_HEADERS])
        self._attendance_ws = sheet
        return sheet

    def load_staff_attendance(self) -> list[dict[str, Any]]:
        import time as _time

        now = _time.monotonic()
        if self._attendance_cache is not None and (now - self._attendance_cache_at) < _CACHE_TTL_SECONDS:
            return copy.deepcopy(self._attendance_cache)
        rows = _retry_429(self._attendance_sheet().get_all_records, default_blank="")
        self._attendance_cache = [
            {column: str(row.get(column, "")).strip() for column in STAFF_ATTENDANCE_HEADERS}
            for row in rows
            if str(row.get("date", "")).strip() and str(row.get("staff_id", "")).strip()
        ]
        self._attendance_cache_at = now
        return copy.deepcopy(self._attendance_cache)

    def upsert_staff_attendance(self, records: list[dict[str, Any]]) -> int:
        sheet = self._attendance_sheet()
        existing_rows = self.load_staff_attendance()
        by_key = {(str(r.get("date", "")).strip(), str(r.get("staff_id", "")).strip().upper()): r for r in existing_rows}
        for incoming in records:
            key = (str(incoming.get("date", "")).strip(), str(incoming.get("staff_id", "")).strip().upper())
            if not key[0] or not key[1]:
                continue
            by_key[key] = _merge_attendance_row(by_key.get(key), incoming)
        merged = sorted(by_key.values(), key=lambda r: (r["date"], r["staff_id"]))
        _retry_429(
            sheet.update,
            "A1",
            [STAFF_ATTENDANCE_HEADERS, *[[row.get(column, "") for column in STAFF_ATTENDANCE_HEADERS] for row in merged]],
        )
        self._attendance_cache = None
        self._attendance_cache_at = 0.0
        return len(records)


def get_storage_repository(config: dict[str, Any] | None = None) -> StorageRepository:
    backend = _backend_name().strip().lower()
    if backend == "gsheets":
        sheet_id = str((config or {}).get("SHEET_ID", "")).strip()
        cache_key = (backend, sheet_id)
        if sheet_id and cache_key in _REPO_CACHE:
            return _REPO_CACHE[cache_key]
        repo = GoogleSheetsAdapter(config)
        if sheet_id:
            _REPO_CACHE[cache_key] = repo
        return repo
    if backend == "supabase":
        return InMemoryStorage()
    raise ValueError(f"Unsupported DATA_BACKEND: {backend}")
