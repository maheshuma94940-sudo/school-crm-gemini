"""Fee rules and storage adapters. Mutations share one host-local writer lock."""
import hashlib
import csv
import functools
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import streamlit as st

from sample_data import demo_rows

ROOT = Path(__file__).resolve().parent
LEGACY = ("student_id", "name", "grade", "roll", "total_fee", "opening_paid",
          "opening_date", "payments", "archived", "paid", "balance", "last_payment")


def money(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 <= number <= 99999999 or number != number.quantize(Decimal(".01")):
            raise ValueError
        return number.quantize(Decimal(".01"))
    except (InvalidOperation, ValueError):
        raise ValueError("Enter an amount between â‚¹0 and â‚¹99,999,999 with up to two decimals.") from None


KEYS = ("student_id","name","grade","section","roll","parent","phone","total_fee",
        "term1","term2","paid","balance","status","last_payment","remarks")
FIELDS = ("Student ID","Student Name","Class","Section","Roll No","Parent Name","Phone Number",
          "Total Fee (\u20b9)","Term 1 Paid (\u20b9)","Term 2 Paid (\u20b9)","Paid (\u20b9)",
          "Balance (\u20b9)","Status","Last Payment","Remarks")
META = ("student_id","opening_paid","opening_term2","opening_date","payments","archived")
PAYMENT_MODES = ("Cash", "UPI", "Bank Transfer")
SYSTEM_LOG_HEADERS = ["Timestamp", "Env", "Level", "Module", "Message", "Traceback", "Context"]
EXAM_MARKS_TITLE = "Exam_Marks"
EXAM_MARK_HEADERS = ["Record_ID", "Academic_Year", "Exam_Name", "Student_ID", "Subject",
                     "Marks_Obtained", "Max_Marks", "Updated_By", "Updated_At"]
EXAM_MARK_KEYS = ("record_id", "academic_year", "exam_name", "student_id", "subject",
                  "marks_obtained", "max_marks", "updated_by", "updated_at")
EXAM_MARK_AUDIT_HEADERS = ["Timestamp", "Student_ID", "Exam_Name", "Subject", "Old_Marks", "New_Marks",
                           "Previous_Updated_By", "Changed_By"]
GOOGLE_SHEETS_READ_RETRIES = 3
GOOGLE_SHEETS_READ_CACHE_TTL = 60


def _google_config_key(config):
    """Return a stable cache key for one Google Sheets credential/sheet pair."""
    raw = config.get("gcp_service_account") or config.get("GOOGLE_SERVICE_ACCOUNT_JSON") or ""
    if not isinstance(raw, str):
        raw = json.dumps(raw, sort_keys=True)
    return json.dumps({
        "credentials": raw,
        "credentials_path": config.get("GOOGLE_APPLICATION_CREDENTIALS", ""),
        "sheet_id": config.get("SHEET_ID", ""),
    }, sort_keys=True)


def _is_google_quota_error(error):
    """Return whether a gspread API error represents an HTTP 429 response."""
    try:
        from gspread.exceptions import APIError
    except ImportError:
        return False
    return isinstance(error, APIError) and getattr(getattr(error, "response", None), "status_code", None) == 429


def retry_google_read(operation, *, retries=GOOGLE_SHEETS_READ_RETRIES, backoff_seconds=1):
    """Retry Google Sheets read/metadata calls after quota-limit responses only."""
    for attempt in range(retries + 1):
        try:
            return operation()
        except Exception as error:
            if not _is_google_quota_error(error) or attempt == retries:
                raise
            time.sleep(backoff_seconds * (2 ** attempt))


@st.cache_resource(show_spinner=False)
def _google_client(config_key):
    """Build one reusable gspread client per credential configuration."""
    import gspread

    config = json.loads(config_key)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    if config["credentials"]:
        return gspread.service_account_from_dict(json.loads(config["credentials"]), scopes=scopes)
    return gspread.service_account(filename=config["credentials_path"], scopes=scopes)


@st.cache_resource(show_spinner=False)
def _google_book(config_key):
    """Open one reusable spreadsheet object per configured Google Sheet."""
    config = json.loads(config_key)
    return retry_google_read(lambda: _google_client(config_key).open_by_key(config["sheet_id"]))


def _google_worksheet(book, title):
    return retry_google_read(lambda: book.worksheet(title))


@st.cache_data(ttl=GOOGLE_SHEETS_READ_CACHE_TTL, show_spinner=False)
def _cached_google_worksheet_values(config_key, title):
    """Cache worksheet values briefly to avoid repeated reads on Streamlit reruns."""
    sheet = _google_worksheet(_google_book(config_key), title)
    return retry_google_read(sheet.get_all_values)


def clear_google_sheet_read_cache():
    """Invalidate cached Google Sheets values after a successful mutation."""
    _cached_google_worksheet_values.clear()


def _exam_decimal(value, label, *, allow_blank=False):
    if value is None or str(value).strip() == "":
        if allow_blank:
            return None
        raise ValueError(f"{label} is required.")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{label} must be a number.") from None
    if not number.is_finite() or number < 0:
        raise ValueError(f"{label} must be zero or greater.")
    return number.normalize() if number != number.to_integral() else number.quantize(Decimal("1"))


def _exam_value(number):
    value = format(number, "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def _exam_record(row):
    return dict(zip(EXAM_MARK_KEYS, list(row) + [""] * (len(EXAM_MARK_KEYS) - len(row))))


def _audit_record(row):
    return dict(zip(("timestamp", "student_id", "exam_name", "subject", "old_marks", "new_marks",
                     "previous_updated_by", "changed_by"), list(row) + [""] * 8))


def _exam_key(record):
    return tuple(record[key] for key in ("academic_year", "exam_name", "student_id", "subject"))


def format_exam_mark_records(records, existing=()):
    """Validate and upsert exam-mark dictionaries without performing storage I/O."""
    merged = [dict(record) for record in existing]
    positions = {_exam_key(record): index for index, record in enumerate(merged)}
    saved = 0
    audit_rows = []
    for source in records:
        values = {key: str(source.get(key, "")).strip() for key in (
            "academic_year", "exam_name", "student_id", "subject", "updated_by")}
        if not all(values[key] for key in ("academic_year", "exam_name", "student_id", "subject")):
            raise ValueError("Academic year, exam, student ID and subject are required.")
        obtained = _exam_decimal(source.get("marks_obtained"), "Marks obtained", allow_blank=True)
        if obtained is None:
            continue
        maximum = _exam_decimal(source.get("max_marks"), "Max marks")
        if maximum == 0 or obtained > maximum:
            raise ValueError("Marks obtained must be between zero and max marks.")
        key = tuple(values[key] for key in ("academic_year", "exam_name", "student_id", "subject"))
        prior = merged[positions[key]] if key in positions else {}
        previous_marks = str(prior.get("marks_obtained", "")).strip()
        changed_by = values["updated_by"]
        record = {
            "record_id": prior.get("record_id") or str(source.get("record_id") or uuid.uuid4()),
            **values,
            "marks_obtained": _exam_value(obtained),
            "max_marks": _exam_value(maximum),
            "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
        if key in positions and previous_marks and previous_marks != record["marks_obtained"]:
            audit_rows.append({
                "timestamp": record["updated_at"],
                "student_id": values["student_id"],
                "exam_name": values["exam_name"],
                "subject": values["subject"],
                "old_marks": previous_marks,
                "new_marks": record["marks_obtained"],
                "previous_updated_by": str(prior.get("updated_by", "")).strip(),
                "changed_by": changed_by,
            })
        if key in positions:
            merged[positions[key]] = record
        else:
            positions[key] = len(merged)
            merged.append(record)
        saved += 1
    return merged, saved, audit_rows


def append_system_log(row_data: list):
    """Append one event to the configured Google Sheets System_Logs worksheet."""
    try:
        from config import load_config
        from gspread.exceptions import WorksheetNotFound

        config = load_config()
        if config.get("MODE", "LOCAL").strip().upper() != "GSHEETS":
            return False

        sheet_id = config.get("SHEET_ID")
        if not sheet_id:
            return False
        book = _google_book(_google_config_key(config))
        try:
            sheet = _google_worksheet(book, "System_Logs")
        except WorksheetNotFound:
            sheet = book.add_worksheet("System_Logs", rows=1000, cols=len(SYSTEM_LOG_HEADERS))
            sheet.update(values=[SYSTEM_LOG_HEADERS], range_name="A1", raw=True)
        sheet.append_row([str(value) for value in row_data], value_input_option="RAW")
        return True
    except Exception as error:
        # Do not call logger.log_event here: it writes through this function.
        logging.getLogger(__name__).warning("Could not append the system log to Google Sheets: %s", error)
        return False


def log_google_sheets_failure(operation):
    """Log and re-raise failures from Google Sheets API operations."""
    def decorator(func):
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except Exception as error:
                from logger import log_event
                log_event("ERROR", "database", f"Google Sheets operation failed: {operation}",
                          error_obj=error)
                raise
        return wrapped
    return decorator


THEMES = {"Royal Navy & Gold": ("#0F2537", "#1B365D", "#D4AF37"),
          "Emerald Finance": ("#053D34", "#12624F", "#98DABC"),
          "Royal Purple": ("#352051", "#57357C", "#D4AFE9")}
DEFAULTS = dict(school_name="AVENUE SCHOOL", school_subtitle="FEE MANAGEMENT PORTAL",
                school_address="Main Campus, India", school_phone="+91 90000 00000", logo_url="",
                academic_year="2026–27", receipt_prefix="REC", theme_preset="Royal Navy & Gold",
                enable_ai_assistant="1", enable_whatsapp="1", whatsapp_delivery="Auto",
                class_fees_json=json.dumps({str(i): 18000 + (i-1)*1200 for i in range(1,11)}))
IMPORT_FIELDS = ("student_id", "name", "grade", "section", "roll", "parent", "phone", "total_fee")
HISTORY_FIELDS = ("academic_year", *KEYS, *META[1:])


def validate_settings(values):
    if values.get("whatsapp_delivery", "Auto") not in ("Auto", "Links only"):
        raise ValueError("Choose Auto or Links only for WhatsApp delivery.")
    for k in DEFAULTS:
        if k != "logo_url" and not values[k].strip():
            raise ValueError(f"{k} is required.")
    if values["logo_url"] and not re.fullmatch(r"https://[^\s/]+(?:/[^\s]*)?", values["logo_url"]):
        raise ValueError("Use an HTTPS logo URL.")
    if values["theme_preset"] not in THEMES or any(values[k] not in ("1","0")
            for k in ("enable_ai_assistant","enable_whatsapp")):
        raise ValueError("Invalid theme or feature selection.")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,16}", values["receipt_prefix"]):
        raise ValueError("Use 1–16 letters, digits or hyphens for the receipt prefix.")
    fees = json.loads(values["class_fees_json"])
    if not isinstance(fees, dict) or set(fees) != {str(i) for i in range(1,11)} or any(money(v)<=0 for v in fees.values()):
        raise ValueError("Enter a positive annual fee for each class.")


def receipts(row):
    paid = money(row["opening_paid"])
    for p in json.loads(row["payments"]):
        paid += money(p["amount"])
        yield {"student_id":row["student_id"], "student_name":row["name"], "class":row["grade"],
               "section":row["section"], "phone":row["phone"], "parent":row["parent"],
               "total_fee":row["total_fee"], "paid":str(paid), "balance":str(money(row["total_fee"])-paid),
               "receipt_no":p["reference"], "term":p.get("term",1), "mode":p.get("mode","Cash"),
               "amount":p["amount"], "date":p["date"], "staff":p.get("staff","Unknown"),
               "reconstructed":"snapshot" not in p, **p.get("snapshot", {})}


def refresh(row):
    history = json.loads(row["payments"])
    second = money(row.get("opening_term2", 0))
    first = money(row["opening_paid"]) - second
    for payment in history:
        if payment.get("term", 1) == 2:
            second += money(payment["amount"])
        else:
            first += money(payment["amount"])
    paid = first + second
    balance = money(row["total_fee"]) - paid
    if min(first, second, balance) < 0:
        raise ValueError("Invalid term allocation or overpayment.")
    row.update(term1=str(first), term2=str(second), paid=str(paid), balance=str(balance),
               status="Paid" if not balance else "Partial" if paid else "Unpaid",
               last_payment=max([row["opening_date"]] + [p["date"] for p in history]))
    return row


def public(row):
    return {key:row[key] for key in KEYS}


def upgrade(rows):
    for row in rows:
        row.update(section="", parent="", phone="", remarks="", opening_term2="0")
        refresh(row)
    return rows


def split(rows):
    main = [[row[k] for k in KEYS] for row in rows]
    ledger = [[row[k] for k in META] for row in rows]
    return [[list(FIELDS)] + main, [list(META)] + ledger]


def combine(main, ledger):
    if tuple(main[0]) != FIELDS or tuple(ledger[0]) != META:
        raise ValueError("Unexpected register or ledger headers.")
    metadata = {r[0]:dict(zip(META,r)) for r in ledger[1:]}
    if {r[0] for r in main[1:]} != set(metadata):
        raise ValueError("Register and ledger student IDs differ.")
    return [dict(dict(zip(KEYS, r + [""] * len(KEYS))), **metadata[r[0]]) for r in main[1:]]


def atomic_write(path, content):
    with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


class LocalCSV:
    def __init__(self, path):
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(".lock")
        self.ledger = self.path.with_suffix(".ledger.csv")
        self.pending = self.path.with_suffix(".pending")
        self.label = "Local CSV"

    def read(self):
        def table(path):
            with path.open(encoding="utf-8-sig", newline="") as stream:
                return list(csv.reader(stream))
        if self.pending.exists():
            raise ValueError("Reload to recover the interrupted save.")
        return combine(table(self.path), table(self.ledger))

    def recover(self):
        import io
        if self.pending.exists():
            payload = json.loads(self.pending.read_bytes())
            if isinstance(payload, dict):
                for key in ("settings", "history"):
                    atomic_write(self.path.with_suffix("." + key + ".json"), json.dumps(payload[key]).encode())
                payload = payload["tables"]
            for path, table in zip((self.path,self.ledger), payload):
                buffer = io.StringIO(newline="")
                csv.writer(buffer).writerows(table)
                atomic_write(path,buffer.getvalue().encode("utf-8-sig"))
            self.pending.unlink()

    def save(self, rows, index):
        atomic_write(self.pending,json.dumps(split(rows)).encode())
        self.recover()

    def extra(self, key):
        path = self.path.with_suffix("." + key + ".json")
        return json.loads(path.read_bytes()) if path.exists() else ({} if key == "settings" else [])

    def put_settings(self, values):
        atomic_write(self.path.with_suffix(".settings.json"), json.dumps(values).encode())

    def rotate(self, rows, settings, history):
        payload = dict(tables=split(rows), settings=settings, history=history)
        atomic_write(self.pending,json.dumps(payload).encode())
        self.recover()

    def initialize(self, demo=True):
        with writer(self.lock_path):
            self.recover()
            if self.path.exists():
                with self.path.open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    if tuple(reader.fieldnames or ()) != LEGACY:
                        return False
                    rows = upgrade(list(reader))
                self.save(rows,0)
                return False
            self.save([refresh(r) for r in demo_rows()] if demo else [],0)
            return True

    def insert_batch(self, existing, added):
        self.store(existing + added)

    def store(self, rows):
        self.save(rows, 0)

    def exam_marks(self):
        path = self.path.with_suffix(".exam_marks.json")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def rename_exam_subject(self, old_subject, new_subject, updated_by=""):
        path = self.path.with_suffix(".exam_marks.json")
        existing = self.exam_marks()
        changed = 0
        for row in existing:
            if str(row.get("subject", "")).strip() == old_subject:
                row["subject"] = new_subject
                if updated_by:
                    row["updated_by"] = updated_by
                changed += 1
        atomic_write(path, json.dumps(existing, ensure_ascii=False).encode("utf-8"))
        return changed

    def delete_exam_subject(self, subject_name):
        path = self.path.with_suffix(".exam_marks.json")
        existing = self.exam_marks()
        kept = [row for row in existing if str(row.get("subject", "")).strip() != subject_name]
        removed = len(existing) - len(kept)
        atomic_write(path, json.dumps(kept, ensure_ascii=False).encode("utf-8"))
        return removed

    def save_exam_marks(self, records):
        path = self.path.with_suffix(".exam_marks.json")
        existing = self.exam_marks()
        merged, saved, _audit_rows = format_exam_mark_records(records, existing)
        atomic_write(path, json.dumps(merged, ensure_ascii=False).encode("utf-8"))
        return saved


@contextmanager
def writer(path):
    # SQLite's host-level file lock coordinates Streamlit sessions and local processes.
    conn = sqlite3.connect(path, timeout=15)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield
    finally:
        conn.close()


class GoogleSheet:
    label = "Google Sheets"

    @log_google_sheets_failure("initialize Google Sheets adapter")
    def __init__(self, config, config_key=None):
        from gspread.exceptions import WorksheetNotFound

        self.config_key = config_key or _google_config_key(config)
        self.book = _google_book(self.config_key)
        self.lock_path = ROOT / "sheets.lock"
        with writer(self.lock_path):
            for title in ("FeeRegister","FeeLedger"):
                try:
                    sheet = _google_worksheet(self.book, title)
                except WorksheetNotFound:
                    sheet = self.book.add_worksheet(title, rows=1000, cols=15)
                    clear_google_sheet_read_cache()
                if sheet.col_count < 15:
                    sheet.resize(cols=15)
                    clear_google_sheet_read_cache()
            self.sheet = _google_worksheet(self.book, "FeeRegister")
            self.ledger = _google_worksheet(self.book, "FeeLedger")
            values = self._values("FeeRegister")
            if not values or tuple(values[0]) == LEGACY:
                if self._values("FeeLedger"):
                    raise ValueError("Unexpected existing ledger.")
                rows = upgrade([dict(zip(LEGACY,r)) for r in values[1:]])
                self.store(rows)

    def _values(self, title):
        config_key = getattr(self, "config_key", None)
        if config_key:
            return _cached_google_worksheet_values(config_key, title)
        return retry_google_read(_google_worksheet(self.book, title).get_all_values)

    def _exam_marks_sheet(self):
        """Use the fee register's existing spreadsheet connection for Exam_Marks."""
        from gspread.exceptions import WorksheetNotFound

        try:
            sheet = _google_worksheet(self.book, EXAM_MARKS_TITLE)
        except WorksheetNotFound:
            sheet = self.book.add_worksheet(EXAM_MARKS_TITLE, rows=1000, cols=len(EXAM_MARK_HEADERS))
            sheet.update(values=[EXAM_MARK_HEADERS], range_name="A1", raw=True)
            clear_google_sheet_read_cache()
            return sheet
        try:
            table = self._values(EXAM_MARKS_TITLE)
        except WorksheetNotFound:
            table = retry_google_read(sheet.get_all_values)
        if not table:
            sheet.update(values=[EXAM_MARK_HEADERS], range_name="A1", raw=True)
            clear_google_sheet_read_cache()
        return sheet

    @log_google_sheets_failure("read exam marks")
    def exam_marks(self):
        sheet = self._exam_marks_sheet()
        from gspread.exceptions import WorksheetNotFound
        try:
            table = self._values(EXAM_MARKS_TITLE)
        except WorksheetNotFound:
            table = retry_google_read(sheet.get_all_values)
        if not table:
            return []
        if not table[0]:
            with writer(self.lock_path):
                sheet.update(values=[EXAM_MARK_HEADERS], range_name="A1", raw=True)
            clear_google_sheet_read_cache()
            return []
        if table[0] != EXAM_MARK_HEADERS:
            raise ValueError("Unexpected Exam_Marks headers.")
        return [_exam_record(row) for row in table[1:] if any(row)]

    @log_google_sheets_failure("rename exam subject")
    def rename_exam_subject(self, old_subject, new_subject, updated_by=""):
        self._exam_marks_sheet()
        existing = self.exam_marks()
        changed = 0
        for row in existing:
            if str(row.get("subject", "")).strip() == old_subject:
                row["subject"] = new_subject
                if updated_by:
                    row["updated_by"] = updated_by
                changed += 1
        if not changed:
            return 0
        table = [EXAM_MARK_HEADERS, *[[record[key] for key in EXAM_MARK_KEYS] for record in existing]]
        self.book.values_batch_update({"valueInputOption": "RAW", "data": [{
            "range": f"{EXAM_MARKS_TITLE}!A1", "values": table,
        }]})
        clear_google_sheet_read_cache()
        return changed

    @log_google_sheets_failure("delete exam subject")
    def delete_exam_subject(self, subject_name):
        self._exam_marks_sheet()
        existing = self.exam_marks()
        kept = [row for row in existing if str(row.get("subject", "")).strip() != subject_name]
        removed = len(existing) - len(kept)
        if not removed:
            return 0
        table = [EXAM_MARK_HEADERS, *[[record[key] for key in EXAM_MARK_KEYS] for record in kept]]
        ws = self._exam_marks_sheet()
        ws.clear()
        self.book.values_batch_update({"valueInputOption": "RAW", "data": [{
            "range": f"{EXAM_MARKS_TITLE}!A1", "values": table,
        }]})
        clear_google_sheet_read_cache()
        return removed

    @log_google_sheets_failure("save exam marks")
    def save_exam_marks(self, records):
        self._exam_marks_sheet()
        existing = self.exam_marks()
        merged, saved, audit_rows = format_exam_mark_records(records, existing)
        if not saved:
            return 0
        table = [EXAM_MARK_HEADERS, *[[record[key] for key in EXAM_MARK_KEYS] for record in merged]]
        self.book.values_batch_update({"valueInputOption": "RAW", "data": [{
            "range": f"{EXAM_MARKS_TITLE}!A1", "values": table,
        }]})
        if audit_rows:
            try:
                sheet = self.extra_sheet("Marks_Audit", len(EXAM_MARK_AUDIT_HEADERS))
                if not retry_google_read(sheet.get_all_values):
                    sheet.update(values=[EXAM_MARK_AUDIT_HEADERS], range_name="A1", raw=True)
                sheet.append_rows([[row["timestamp"], row["student_id"], row["exam_name"], row["subject"],
                                    row["old_marks"], row["new_marks"], row["previous_updated_by"],
                                    row["changed_by"]] for row in audit_rows], value_input_option="RAW")
            except Exception as error:
                from logger import log_event
                log_event("ERROR", "database", "Could not write marks audit log.", error_obj=error)
                raise
        clear_google_sheet_read_cache()
        return saved

    @log_google_sheets_failure("read auxiliary worksheet")
    def extra(self, key):
        from gspread.exceptions import WorksheetNotFound
        title = "SchoolSettings" if key == "settings" else "SchoolHistory" if key == "history" else "Marks_Audit"
        try:
            table = self._values(title)
        except WorksheetNotFound:
            table = []
        if key == "settings":
            if table and table[0] != ["key","value"]:
                raise ValueError("Unexpected SchoolSettings headers.")
            return {r[0]:r[1] if len(r)>1 else "" for r in table[1:]}
        if key == "history":
            if table and tuple(table[0]) != HISTORY_FIELDS:
                raise ValueError("Unexpected SchoolHistory headers.")
            return [dict(zip(HISTORY_FIELDS,r)) for r in table[1:]]
        if table and tuple(table[0]) != tuple(EXAM_MARK_AUDIT_HEADERS):
            raise ValueError("Unexpected Marks_Audit headers.")
        return [dict(zip(("timestamp", "student_id", "exam_name", "subject", "old_marks", "new_marks",
                          "previous_updated_by", "changed_by"), r)) for r in table[1:]]

    @log_google_sheets_failure("access auxiliary worksheet")
    def extra_sheet(self, title, width):
        from gspread.exceptions import WorksheetNotFound
        try:
            return _google_worksheet(self.book, title)
        except WorksheetNotFound:
            sheet = self.book.add_worksheet(title, rows=1000, cols=width)
            clear_google_sheet_read_cache()
            return sheet

    @log_google_sheets_failure("write school settings")
    def put_settings(self, values):
        sheet = self.extra_sheet("SchoolSettings", 2)
        sheet.update(values=[["key","value"], *map(list,values.items())], range_name="A1", raw=True)
        clear_google_sheet_read_cache()

    @log_google_sheets_failure("rotate school records")
    def rotate(self, rows, settings, history):
        tables = list(zip((self.sheet, self.ledger), split(rows)))
        tables.append((self.extra_sheet("SchoolSettings",2), [["key","value"], *map(list,settings.items())]))
        tables.append((self.extra_sheet("SchoolHistory",len(HISTORY_FIELDS)),
                       [list(HISTORY_FIELDS), *[[r[k] for k in HISTORY_FIELDS] for r in history]]))
        self.replace_tables(tables)

    @log_google_sheets_failure("read fee register")
    def read(self):
        return combine(self._values("FeeRegister"), self._values("FeeLedger"))

    @log_google_sheets_failure("store fee register")
    def store(self, rows):
        # The bounded columns belong to the register. updateCells clears surplus
        # values below the supplied rows, including the old last row on deletion.
        self.replace_tables(zip((self.sheet, self.ledger), split(rows)))

    @log_google_sheets_failure("insert student batch")
    def insert_batch(self, existing, added):
        main, ledger = split(added)
        start = len(existing) + 2
        self.book.values_batch_update({"valueInputOption":"RAW","data":[
            {"range":f"FeeRegister!A{start}","values":main[1:]},
            {"range":f"FeeLedger!A{start}","values":ledger[1:]}]})
        clear_google_sheet_read_cache()

    @log_google_sheets_failure("replace worksheet tables")
    def replace_tables(self, tables):
        requests = []
        for sheet, table in tables:
            if len(table) > sheet.row_count:
                requests.append({"appendDimension":{"sheetId":sheet.id, "dimension":"ROWS",
                                                    "length":len(table)-sheet.row_count}})
            requests.append({"updateCells": {
                "range": {"sheetId": sheet.id, "startRowIndex": 0, "startColumnIndex": 0,
                          "endColumnIndex": len(table[0])},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": str(value)}}
                                     for value in row]} for row in table],
                "fields": "userEnteredValue",
            }})
        self.book.batch_update({"requests": requests})
        clear_google_sheet_read_cache()

    @log_google_sheets_failure("save fee register")
    def save(self, rows, index):
        main, ledger = split(rows)
        self.book.values_batch_update({"valueInputOption":"RAW","data":[
            {"range":"FeeRegister!A1","values":main},{"range":"FeeLedger!A1","values":ledger}]})
        clear_google_sheet_read_cache()

class Register:
    def __init__(self, adapter, role="staff"):
        self.adapter = adapter
        self.role = role

    def records(self):
        rows = self.adapter.read()
        if len({r["student_id"] for r in rows}) != len(rows):
            raise ValueError("Duplicate student IDs in the register. Check the source.")
        return [refresh(r) for r in rows]

    def students(self):
        with writer(self.adapter.lock_path):
            return [public(r) for r in self.records() if r["archived"] == "0"]

    def archived_students(self):
        with writer(self.adapter.lock_path):
            return [public(r) for r in self.records() if r["archived"] == "1"]

    def overview(self, day):
        totals = {mode: Decimal("0.00") for mode in PAYMENT_MODES}
        with writer(self.adapter.lock_path):
            rows = [r for r in self.records() if r["archived"] == "0"]
            for row in rows:
                for receipt in json.loads(row["payments"]):
                    if receipt["date"] == day:
                        totals[receipt.get("mode", "Cash")] += money(receipt["amount"])
            return [public(r) for r in rows], totals

    def school_settings(self, name=None):
        with writer(self.adapter.lock_path):
            values = self.adapter.extra("settings")
            defaults = {**DEFAULTS, "school_name":name or DEFAULTS["school_name"]}
            if not defaults.keys() <= values.keys():
                values = {**defaults, **values}
                self.adapter.put_settings(values)
            validate_settings(values)
            return values

    def exam_marks(self):
        try:
            with writer(self.adapter.lock_path):
                return self.adapter.exam_marks()
        except Exception as error:
            from logger import log_event
            log_event("ERROR", "database", "Could not read exam marks.", error_obj=error)
            raise

    def marks_audit(self):
        try:
            with writer(self.adapter.lock_path):
                return self.adapter.extra("marks_audit")
        except Exception:
            return []

    def rename_exam_subject(self, old_subject, new_subject, updated_by=""):
        old_clean = str(old_subject or "").strip()
        new_clean = str(new_subject or "").strip()
        if not old_clean or not new_clean:
            raise ValueError("Both old and new subject names are required.")
        if old_clean in {"Telugu", "Hindi", "English", "Maths", "Science", "Social"}:
            raise ValueError("Standard school subjects cannot be renamed.")
        with writer(self.adapter.lock_path):
            changed = self.adapter.rename_exam_subject(old_clean, new_clean, updated_by=updated_by)
        return f"Renamed '{old_clean}' to '{new_clean}' ({changed} record{'s' if changed != 1 else ''} updated)."

    def delete_exam_subject(self, subject_name):
        target_subj = str(subject_name or "").strip()
        if not target_subj:
            raise ValueError("Select a custom subject to delete.")
        if target_subj in {"Telugu", "Hindi", "English", "Maths", "Science", "Social"}:
            raise ValueError("Standard school subjects cannot be deleted.")
        with writer(self.adapter.lock_path):
            removed = self.adapter.delete_exam_subject(target_subj)
        return f"Deleted custom subject '{target_subj}' ({removed} record{'s' if removed != 1 else ''} removed)."

    def save_exam_marks(self, records):
        try:
            with writer(self.adapter.lock_path):
                saved = self.adapter.save_exam_marks(records)
        except Exception as error:
            from logger import log_event
            log_event("ERROR", "database", "Could not save exam marks.", error_obj=error)
            raise
        return f"Saved {saved} exam mark record{'s' if saved != 1 else ''}."

    def _developer(self):
        if self.role != "developer":
            raise ValueError("Developer access required.")

    def update_settings(self, changes):
        self._developer()
        if changes.keys() - DEFAULTS.keys():
            raise ValueError("Unknown school setting.")
        with writer(self.adapter.lock_path):
            values = {**DEFAULTS, **self.adapter.extra("settings"), **changes}
            validate_settings(values)
            self.adapter.put_settings(values)
        return "School settings saved."

    def transactions(self, student_id=None, *, current_year=False):
        if student_id is None and self.role not in ("principal","developer"):
            raise ValueError("Management access required.")
        with writer(self.adapter.lock_path):
            rows = self.records()
            if not current_year:
                rows.extend(self.adapter.extra("history"))
            events = [p for r in rows if student_id is None or r["student_id"] == student_id
                      for p in receipts(r)]
            return sorted(events, key=lambda p:p["date"], reverse=True)

    def import_students(self, profiles):
        self._developer()
        if not profiles:
            raise ValueError("The upload is empty.")
        with writer(self.adapter.lock_path):
            rows = self.records()
            count = len(rows)
            for line, profile in enumerate(profiles,2):
                try:
                    values = {key:str(profile[key]).strip() for key in IMPORT_FIELDS}
                    self._upsert(rows, **values, create=True)
                except (KeyError, ValueError) as err:
                    raise ValueError(f"Row {line}: {err}") from err
            self.adapter.insert_batch(rows[:count], rows[count:])
        return f"Imported {len(profiles)} students."

    def _backup(self):
        main, ledger = split(self.adapter.read())
        return dict(FeeRegister=main, FeeLedger=ledger, SchoolSettings=self.adapter.extra("settings"),
                    SchoolHistory=self.adapter.extra("history"))

    def backup(self):
        self._developer()
        with writer(self.adapter.lock_path):
            return json.dumps(self._backup(), ensure_ascii=False, sort_keys=True).encode()

    def rollover(self, target, carry, backup_digest):
        self._developer()
        with writer(self.adapter.lock_path):
            backup = self._backup()
            content = json.dumps(backup, ensure_ascii=False, sort_keys=True).encode()
            if hashlib.sha256(content).hexdigest() != backup_digest:
                raise ValueError("Data changed. Download a fresh backup and review the rollover again.")
            settings = backup["SchoolSettings"]
            year = settings["academic_year"]
            if not re.fullmatch(r"\d{4}[-–]\d{2,4}",target) or target[:4] <= year[:4] or target.replace("–","-").split("-")[1] not in (str(int(target[:4])+1), str(int(target[:4])+1)[-2:]):
                raise ValueError("Choose a later academic year, for example 2027–28.")
            rows = [refresh(r) for r in combine(backup["FeeRegister"],backup["FeeLedger"])]
            history = backup["SchoolHistory"]
            fees = json.loads(settings["class_fees_json"])
            for row in rows:
                if row["archived"] == "1":
                    continue
                if row["grade"] == "10":
                    row["archived"] = "1"
                    continue
                history.append(dict(row, academic_year=year))
                grade = str(int(row["grade"]) + 1)
                fee = money(fees[grade]) + (money(row["balance"]) if carry else 0)
                row.update(grade=grade,total_fee=str(money(fee)),opening_paid="0",opening_term2="0",
                           opening_date="",payments="[]")
                refresh(row)
            self.adapter.rotate(rows, dict(settings,academic_year=target), history)
        return "Academic year rollover complete."

    def demo_control(self, action, digest=None):
        self._developer()
        with writer(self.adapter.lock_path):
            if action == "load":
                if self.records() or self.adapter.extra("history"):
                    raise ValueError("Load demo records into an empty school.")
                self.adapter.store([refresh(r) for r in demo_rows()])
            elif action == "clear":
                raw = json.dumps(self._backup(), ensure_ascii=False, sort_keys=True).encode()
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Prepare a current backup before clearing this school.")
                self.adapter.rotate([],self.adapter.extra("settings"),[])
            else:
                raise ValueError("Unknown demo operation.")
        return "School records updated."

    def delete_student(self, student_id):
        if self.role not in ("principal", "developer"):
            raise ValueError("Only the principal can permanently delete a student.")
        with writer(self.adapter.lock_path):
            rows = self.records()
            remaining = [r for r in rows if r["student_id"] != student_id]
            if len(remaining) == len(rows):
                raise ValueError("Student ID not found.")
            history = self.adapter.extra("history")
            kept = [r for r in history if r["student_id"] != student_id]
            if len(kept) != len(history):
                self.adapter.rotate(remaining, self.adapter.extra("settings"), kept)
            else:
                self.adapter.store(remaining)
        return "Student and payment history permanently deleted."

    def save_student(self, student_id, name, grade, roll, total_fee, *, section, parent, phone, remarks="", create=False):
        with writer(self.adapter.lock_path):
            rows = self.records()
            index = self._upsert(rows, student_id, name, grade, roll, total_fee, section=section,
                                 parent=parent, phone=phone, remarks=remarks, create=create)
            self.adapter.save(rows, index)

    def _upsert(self, rows, student_id, name, grade, roll, total_fee, *, section, parent, phone, remarks="", create=False):
        student_id, name = student_id.strip().upper(), name.strip()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,29}", student_id):
            raise ValueError("Use a unique ID of 1â€“30 letters, digits or hyphens.")
        section, parent, phone = section.strip().upper(), parent.strip(), phone.strip()
        if not section or not parent or not re.fullmatch(r"[0-9]{10}",phone):
            raise ValueError("Section, parent name and a 10-digit phone number are required.")
        if money(total_fee) <= 0 or not str(roll).isdigit() or not str(grade).isdigit():
            raise ValueError("Enter a positive fee and whole class and roll numbers.")
        if not name or len(name) > 100 or not 1 <= int(grade) <= 10 or int(roll) < 1:
            raise ValueError("Check name, class and roll number.")
        index = next((i for i, r in enumerate(rows) if r["student_id"] == student_id), len(rows))
        if create != (index == len(rows)):
            raise ValueError("Student ID already exists." if create else "Student ID not found.")
        if not create and self.role not in ("principal", "developer"):
            old = rows[index]
            if (str(grade), str(roll), money(total_fee)) != (old["grade"], old["roll"], money(old["total_fee"])):
                raise ValueError("Only the principal can change class, roll number or total fee. Reload the profile.")
        if any(r["archived"] == "0" and r["grade"] == str(grade) and r["section"] == section and r["roll"] == str(roll)
               and r["student_id"] != student_id for r in rows):
            raise ValueError("This class and roll number are already assigned.")
        if create:
            rows.append(dict(opening_term2="0", opening_paid="0", opening_date="", payments="[]", archived="0"))
        if rows[index]["archived"] != "0":
            raise ValueError("This student has been archived.")
        rows[index].update(student_id=student_id, name=name, grade=str(grade), section=section, parent=parent, phone=phone, remarks=remarks.strip(),
                           roll=str(roll), total_fee=str(money(total_fee)))
        refresh(rows[index])
        return index

    def archive(self, student_id):
        with writer(self.adapter.lock_path):
            rows = self.records()
            index = self._active_index(rows, student_id)
            if money(rows[index]["balance"]):
                raise ValueError("Only settled accounts can be archived.")
            rows[index]["archived"] = "1"
            self.adapter.save(rows, index)

    def unarchive(self, student_id):
        with writer(self.adapter.lock_path):
            rows = self.records()
            for index, row in enumerate(rows):
                if row["student_id"] == student_id and row["archived"] == "1":
                    position = (row["grade"], row["section"], row["roll"])
                    if any(other["archived"] == "0"
                           and (other["grade"], other["section"], other["roll"]) == position
                           for other in rows):
                        raise ValueError("This class, section and roll number are already assigned to an active student.")
                    row["archived"] = "0"
                    self.adapter.save(rows, index)
                    return "Student account restored."
            raise ValueError("Archived student ID not found.")

    @staticmethod
    def _active_index(rows, student_id):
        for i, r in enumerate(rows):
            if r["student_id"] == student_id and r["archived"] == "0":
                return i
        raise ValueError("Active student ID not found.")

    def payment(self, student_id, amount, reference, staff, paid_on, term, mode="Cash", *, receipt_out=None):
        if mode not in PAYMENT_MODES:
            raise ValueError("Choose a valid payment mode.")
        if term not in (1,2):
            raise ValueError("Choose Term 1 or Term 2.")
        amount = money(amount)
        reference = reference.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9/-]{2,59}", reference):
            raise ValueError("Enter a unique receipt or bank reference (3â€“60 characters).")
        if date.fromisoformat(paid_on) > date.today() or amount == 0:
            raise ValueError("Enter a positive payment dated today or earlier.")
        with writer(self.adapter.lock_path):
            rows = self.records()
            for row in rows:
                for previous in json.loads(row["payments"]):
                    if previous["reference"] == reference:
                        if previous.get("mode", "Cash") == mode and previous.get("term",1) == term and (row["student_id"], money(previous["amount"]), previous["date"]) == (student_id, amount, paid_on):
                            return "This payment was already recorded."
                        raise ValueError("That reference belongs to another payment.")
            if any(p["receipt_no"] == reference for old in self.adapter.extra("history") for p in receipts(old)):
                raise ValueError("That reference belongs to a prior academic year.")
            index = self._active_index(rows, student_id)
            row = rows[index]
            if amount > money(row["balance"]):
                raise ValueError("Payment exceeds the current balance.")
            history = json.loads(row["payments"])
            snapshot = dict(student_name=row["name"], parent=row["parent"], phone=row["phone"],
                            section=row["section"], total_fee=row["total_fee"],
                            paid=str(money(row["paid"]) + amount), balance=str(money(row["balance"]) - amount))
            snapshot["class"] = row["grade"]
            history.append(dict(snapshot=snapshot, reference=reference, amount=str(amount), date=paid_on, term=term, staff=staff, mode=mode))
            row["payments"] = json.dumps(history, separators=(",", ":"))
            refresh(row)
            self.adapter.save(rows, index)
            if receipt_out is not None:
                receipt_out.update(
                    receipt_no=reference, student_id=student_id, student_name=row["name"],
                    section=row["section"], parent=row["parent"], phone=row["phone"],
                    term=term, mode=mode, amount=str(amount), date=paid_on, staff=staff,
                    total_fee=row["total_fee"], paid=row["paid"], balance=row["balance"],
                )
                receipt_out["class"] = row["grade"]
            return "Payment recorded."


@st.cache_resource(show_spinner=False)
def _cached_google_sheet_adapter(config_key):
    return GoogleSheet(json.loads(config_key), config_key)


def connect(config, role="staff"):
    mode = config.get("MODE", "LOCAL").strip().upper()
    if mode not in {"LOCAL", "GSHEETS"}:
        raise ValueError("MODE must be LOCAL or GSHEETS.")
    warning = ""
    if mode == "GSHEETS":
        if config.get("SHEET_ID") and any(config.get(k) for k in (
                "gcp_service_account", "GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_APPLICATION_CREDENTIALS")):
            return Register(_cached_google_sheet_adapter(_google_config_key(config)), role), warning
        if config.get("TENANT_ID"):
            raise ValueError("Configure Google Sheets credentials for this school.")
        warning = "Google Sheets configuration is incomplete. Using a separate local demo register."
    folder = ROOT / "tenants" / config["TENANT_ID"] if config.get("TENANT_ID") else ROOT
    folder.mkdir(parents=True, exist_ok=True)
    adapter = LocalCSV(folder / "students_data.csv")
    adapter.initialize(demo=not config.get("TENANT_ID"))
    return Register(adapter, role), warning
