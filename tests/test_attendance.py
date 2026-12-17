"""Unit tests for flexible biometric staff attendance module."""

from __future__ import annotations

import pytest

from attendance import (
    aggregate_punch_rows,
    build_meeting_summary_text,
    build_sample_biometric_excel,
    can_upload_attendance,
    can_view_attendance_reports,
    detect_columns,
    evaluate_attendance_record,
    merge_daily_batches,
    read_biometric_file,
    summarize_monthly_attendance,
)
from storage import InMemoryStorage


def test_role_permissions_separate_admin_upload_and_principal_reports():
    assert can_upload_attendance("admin")
    assert not can_view_attendance_reports("admin")
    assert can_upload_attendance("principal")
    assert can_view_attendance_reports("principal")
    assert can_upload_attendance("developer")
    assert can_view_attendance_reports("developer")
    assert not can_upload_attendance("teacher")
    assert not can_view_attendance_reports("teacher")


def test_sample_in_and_out_excel_round_trip_merge_without_duplicates():
    in_bytes = build_sample_biometric_excel("in")
    out_bytes = build_sample_biometric_excel("out")
    in_df = read_biometric_file(in_bytes, "morning_in.xlsx")
    out_df = read_biometric_file(out_bytes, "evening_out.xlsx")

    col_map = detect_columns(list(in_df.columns))
    in_batch = aggregate_punch_rows(in_df, col_map, source_name="morning_in.xlsx", uploaded_by="admin")
    out_batch = aggregate_punch_rows(out_df, col_map, source_name="evening_out.xlsx", uploaded_by="admin")

    # Merge twice to prove idempotent duplicate safety
    merged = merge_daily_batches([in_batch, out_batch, in_batch])
    emp1_dec15 = next(r for r in merged if r["date"] == "2026-12-15" and r["staff_id"] == "EMP01")
    assert emp1_dec15["in_time"] == "08:55"
    assert emp1_dec15["out_time"] == "16:35"

    emp4_dec15 = next(r for r in merged if r["date"] == "2026-12-15" and r["staff_id"] == "EMP04")
    assert emp4_dec15["in_time"] == "09:00"
    assert emp4_dec15["out_time"] == ""

    repo = InMemoryStorage()
    repo.upsert_staff_attendance(in_batch)
    repo.upsert_staff_attendance(out_batch)
    repo.upsert_staff_attendance(in_batch)
    loaded = repo.load_staff_attendance()
    assert len(loaded) == len(merged)


def test_grace_periods_and_missing_out_punch_never_counts_as_early_exit():
    timings = {"start_time": "09:00", "late_grace_minutes": 10, "end_time": "16:30", "early_grace_minutes": 5}

    on_time = evaluate_attendance_record({"date": "2026-12-15", "staff_id": "E1", "staff_name": "A", "in_time": "09:10", "out_time": "16:25"}, timings)
    assert on_time["Late Mins"] == 0
    assert on_time["Early Exit Mins"] == 0
    assert "On Time" in on_time["Status"]

    late_and_early = evaluate_attendance_record({"date": "2026-12-15", "staff_id": "E2", "staff_name": "B", "in_time": "09:11", "out_time": "16:24"}, timings)
    assert late_and_early["Late Mins"] == 11
    assert late_and_early["Early Exit Mins"] == 6

    missing_out = evaluate_attendance_record({"date": "2026-12-15", "staff_id": "E3", "staff_name": "C", "in_time": "09:00", "out_time": ""}, timings)
    assert missing_out["Early Exit Mins"] == 0
    assert missing_out["Missing Punch"] is True
    assert "Missing Out Punch" in missing_out["Status"]


def test_monthly_summary_and_meeting_brief():
    records = [
        {"date": "2026-12-15", "staff_id": "EMP02", "staff_name": "Ravi Kumar", "in_time": "09:18", "out_time": "16:30"},
        {"date": "2026-12-16", "staff_id": "EMP02", "staff_name": "Ravi Kumar", "in_time": "09:25", "out_time": "16:10"},
    ]
    summary, by_staff = summarize_monthly_attendance(records, month_prefix="2026-12")
    assert len(summary) == 1
    assert summary[0]["Present Days"] == 2
    assert summary[0]["Late Days"] == 2
    assert summary[0]["Total Late Mins"] == 43
    assert summary[0]["Early Exits"] == 1
    assert summary[0]["Total Early Mins"] == 20

    brief = build_meeting_summary_text("Ravi Kumar", "EMP02", "2026-12", by_staff["EMP02"])
    assert "2026-12-15" in brief
    assert "43 mins" in brief
