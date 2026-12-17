"""Pure staff authentication and permission helpers."""

from __future__ import annotations

import hashlib
import time
from typing import Any


def hash_pin(pin: str) -> str:
    pin = str(pin).strip()
    if not pin.isdigit() or not (4 <= len(pin) <= 6):
        raise ValueError("PIN must be 4 to 6 numeric digits.")
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()


def verify_pin(pin: str, pin_hash: str) -> bool:
    try:
        return hash_pin(pin) == str(pin_hash)
    except ValueError:
        return False


def _split_csv(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    if not text:
        return []
    if text.upper() == "ALL":
        return ["ALL"]
    return [part.strip() for part in text.split(",") if part.strip()]


def authenticate_staff(username: str, pin: str, staff_records: list[dict], failed_attempts: dict) -> tuple[bool, dict | None, str]:
    now = time.time()
    lock = failed_attempts.get(username)
    if isinstance(lock, dict):
        locked_until = float(lock.get("locked_until", 0))
        if locked_until > now:
            return False, None, "Account locked. Try again later."
        if locked_until and locked_until <= now:
            failed_attempts.pop(username, None)
    user = next((record for record in staff_records if str(record.get("username")) == str(username)), None)
    if not user:
        return False, None, "Invalid username or PIN."
    if str(user.get("status", "")).lower() != "active":
        return False, None, "Staff account is not active."
    if verify_pin(pin, user.get("pin_hash", "")):
        failed_attempts.pop(username, None)
        return True, user, "Authenticated successfully."
    attempts = int(failed_attempts.get(username, {}).get("count", 0)) + 1 if isinstance(failed_attempts.get(username), dict) else int(failed_attempts.get(username, 0)) + 1
    if attempts >= 5:
        failed_attempts[username] = {"count": attempts, "locked_until": now + 60}
        return False, None, "Too many failed attempts. Account locked for 60 seconds."
    failed_attempts[username] = {"count": attempts, "locked_until": 0}
    return False, None, "Invalid username or PIN."


def change_staff_pin(current_pin: str, new_pin: str, confirm_pin: str, staff_record: dict) -> tuple[str, bool]:
    if not verify_pin(current_pin, staff_record.get("pin_hash", "")):
        raise ValueError("Current PIN is incorrect.")
    new_pin = str(new_pin).strip()
    confirm_pin = str(confirm_pin).strip()
    if not new_pin.isdigit() or not (4 <= len(new_pin) <= 6):
        raise ValueError("New PIN must be 4 to 6 numeric digits.")
    if new_pin != confirm_pin:
        raise ValueError("New PIN and confirmation do not match.")
    if verify_pin(new_pin, staff_record.get("pin_hash", "")):
        raise ValueError("New PIN must differ from the current PIN.")
    return hash_pin(new_pin), False


def visible_classes_for_user(user: dict, all_classes: list[str]) -> list[str]:
    if str(user.get("role", "")).lower() in {"admin", "principal", "developer"} or user.get("read_all_classes") is True:
        return list(all_classes)
    assigned = _split_csv(user.get("assigned_classes"))
    if assigned == ["ALL"]:
        return list(all_classes)
    return assigned


def can_write_class(user: dict, class_section: str) -> bool:
    if str(user.get("role", "")).lower() in {"admin", "principal", "developer"}:
        return True
    assigned = _split_csv(user.get("assigned_classes"))
    return "ALL" in assigned or class_section in assigned


def writable_subjects_for_user(user: dict, class_section: str, all_subjects: list[str]) -> list[str]:
    if not can_write_class(user, class_section):
        return []
    if str(user.get("role", "")).lower() in {"admin", "principal", "developer"} or str(user.get("assigned_subjects", "")).strip().upper() == "ALL":
        return list(all_subjects)
    return _split_csv(user.get("assigned_subjects"))


def is_exam_locked(locked_exams: list[dict], academic_year: str, exam_name: str) -> bool:
    for record in locked_exams:
        if str(record.get("academic_year")) == str(academic_year) and str(record.get("exam_name")) == str(exam_name):
            return _split_csv(record.get("locked"))[0].lower() == "true" if isinstance(record.get("locked"), str) else bool(record.get("locked"))
    return False


def mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) <= 5:
        return digits
    return digits[:5] + "*" * (len(digits) - 5)
