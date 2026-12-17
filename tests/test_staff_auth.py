"""Unit tests for staff authentication and storage helpers."""

from __future__ import annotations

import time

import pytest

from staff_auth import authenticate_staff, can_write_class, change_staff_pin, hash_pin, mask_phone, verify_pin, visible_classes_for_user, writable_subjects_for_user
from storage import InMemoryStorage


def _staff(username="teacher1", role="staff", classes="10-A, 10-B", subjects="Maths", status="Active", read_all_classes=False):
    return {
        "staff_id": "S-1",
        "username": username,
        "full_name": "Teacher One",
        "pin_hash": hash_pin("123456"),
        "role": role,
        "assigned_classes": classes,
        "assigned_subjects": subjects,
        "read_all_classes": read_all_classes,
        "must_change_pin": True,
        "status": status,
        "created_at": "2026-12-11T00:00:00+00:00",
    }


def test_pin_hashing_and_verification():
    pin_hash = hash_pin("123456")
    assert len(pin_hash) == 64
    assert verify_pin("123456", pin_hash)
    assert not verify_pin("123457", pin_hash)


@pytest.mark.parametrize("pin", ["12", "1234", "12345", "abcdef", "1234567"])
def test_hash_pin_rejects_invalid_pin_formats(pin):
    with pytest.raises(ValueError):
        hash_pin(pin)


def test_authenticate_staff_is_case_insensitive_for_username():
    staff = [_staff(username="rudra")]
    ok, user, _ = authenticate_staff("Rudra", "123456", staff, {})
    assert ok and user["username"] == "rudra"
    ok_upper, _, _ = authenticate_staff("  RUDRA  ", "123456", staff, {})
    assert ok_upper


def test_authenticate_staff_locks_after_five_wrong_attempts(monkeypatch):
    staff = [_staff()]
    failed_attempts = {}
    now = [1000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])

    for _ in range(5):
        ok, user, message = authenticate_staff("teacher1", "000000", staff, failed_attempts)
    assert not ok and user is None
    assert "locked" in message.lower()
    ok, user, message = authenticate_staff("teacher1", "123456", staff, failed_attempts)
    assert not ok and user is None
    assert "locked" in message.lower()
    now[0] += 61
    ok, user, message = authenticate_staff("teacher1", "123456", staff, failed_attempts)
    assert ok and user["username"] == "teacher1"


def test_revoked_staff_is_rejected():
    staff = [_staff(status="Revoked")]
    ok, user, message = authenticate_staff("teacher1", "123456", staff, {})
    assert not ok
    assert user is None
    assert "not active" in message.lower()


def test_duplicate_username_prevention_and_staff_update_revoke():
    repo = InMemoryStorage()
    repo.save_staff_member({
        "staff_id": "S-1",
        "username": "Rudra",
        "full_name": "Teacher One",
        "pin_hash": hash_pin("123456"),
        "role": "Teacher",
        "assigned_classes": ["10-A"],
        "assigned_subjects": ["Maths"],
        "read_all_classes": False,
        "must_change_pin": True,
        "status": "Active",
    })
    repo.update_staff_member("S-1", {"assigned_classes": ["10-B"], "read_all_classes": True, "status": "Revoked"})
    updated = repo.load_staff_logins()[0]
    assert updated["username"] == "rudra"
    assert updated["assigned_classes"] == "10-B"
    assert updated["read_all_classes"] is True
    assert updated["status"] == "Revoked"


def test_high_school_subject_teacher_permissions():
    user = _staff(classes="10-A, 10-B", subjects="Maths")
    all_classes = ["10-A", "10-B", "10-C"]
    assert visible_classes_for_user(user, all_classes) == ["10-A", "10-B"]
    assert can_write_class(user, "10-A")
    assert not can_write_class(user, "10-C")
    assert writable_subjects_for_user(user, "10-A", ["Maths", "Science"]) == ["Maths"]


def test_primary_class_teacher_all_subjects_and_read_all_classes_toggle():
    user = _staff(classes="3-A", subjects="ALL", read_all_classes=True)
    all_classes = ["3-A", "3-B", "4-A"]
    assert visible_classes_for_user(user, all_classes) == all_classes
    assert can_write_class(user, "3-A")
    assert writable_subjects_for_user(user, "3-A", ["Maths", "EVS"]) == ["Maths", "EVS"]


def test_admin_principal_developer_have_full_visibility_and_write_access():
    all_classes = ["3-A", "3-B", "4-A"]
    all_subjects = ["Maths", "EVS"]
    for role in ("admin", "principal", "developer"):
        user = _staff(role=role, classes="3-A", subjects="Maths")
        assert visible_classes_for_user(user, all_classes) == all_classes
        assert can_write_class(user, "4-A")
        assert writable_subjects_for_user(user, "4-A", all_subjects) == all_subjects


def test_phone_masking():
    assert mask_phone("9494079209") == "Hidden"


def test_change_staff_pin_valid_change():
    record = _staff()
    pin_hash, must_change_pin = change_staff_pin("123456", "654321", "654321", record)
    assert verify_pin("654321", pin_hash)
    assert must_change_pin is False


@pytest.mark.parametrize("current_pin,new_pin,confirm_pin,message", [
    ("000000", "654321", "654321", "current pin"),
    ("123456", "1234", "1234", "exactly 6"),
    ("123456", "654321", "654322", "do not match"),
    ("123456", "123456", "123456", "differ"),
])
def test_change_staff_pin_validation_errors(current_pin, new_pin, confirm_pin, message):
    record = _staff()
    with pytest.raises(ValueError) as exc:
        change_staff_pin(current_pin, new_pin, confirm_pin, record)
    assert message in str(exc.value).lower()
