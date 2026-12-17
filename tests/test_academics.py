"""Unit coverage for Phase 2 Academics helpers."""
import importlib
import sys
from types import ModuleType

from academics import build_class_mark_records, build_scorecard_message, build_whatsapp_link, cutoff_rows, grade_badge, student_academic_summary, subject_options
from staff_auth import is_exam_locked, mask_phone
import database
from database import EXAM_MARK_HEADERS, EXAM_MARKS_TITLE, LocalCSV, format_exam_mark_records
from config import login_accounts


def test_academics_imports_cleanly():
    assert importlib.import_module("academics")


def test_cutoff_rows_joins_students_and_sorts_lowest_marks_first():
    students = [
        {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "phone": "9000000001"},
        {"student_id": "S-2", "name": "Bala", "grade": "5", "section": "A", "phone": "9000000002"},
        {"student_id": "S-3", "name": "Chitra", "grade": "5", "section": "B", "phone": "9000000003"},
    ]
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Maths", "marks_obtained": "14", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-2", "subject": "Maths", "marks_obtained": "9", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-3", "subject": "Maths", "marks_obtained": "2", "max_marks": "25"},
    ]

    rows, evaluated = cutoff_rows(
        records, students, academic_year="2026–27", exam_name="FA1", grade="5", section="A",
        subject="Maths", cutoff=15,
    )

    assert [row["Student_ID"] for row in rows] == ["S-2", "S-1"]
    assert rows[0]["Shortfall"] == 6.0
    assert len(evaluated) == 2


def test_batch_record_formatting_upserts_existing_exam_mark():
    existing = [{
        "record_id": "existing-id", "academic_year": "2026–27", "exam_name": "FA1",
        "student_id": "S-1", "subject": "Maths", "marks_obtained": "10", "max_marks": "25",
        "updated_by": "old-user", "updated_at": "2026-01-01T00:00:00+00:00",
    }]
    batch = build_class_mark_records(
        [{"Student_ID": "S-1", "Marks_Obtained": 18}, {"Student_ID": "S-2", "Marks_Obtained": ""}],
        academic_year="2026–27", exam_name="FA1", subject="Maths", max_marks=25, updated_by="teacher",
    )

    merged, saved, audits = format_exam_mark_records(batch, existing)

    assert saved == 1
    assert len(merged) == 1
    assert merged[0]["record_id"] == "existing-id"
    assert merged[0]["marks_obtained"] == "18"
    assert merged[0]["max_marks"] == "25"
    assert merged[0]["updated_by"] == "teacher"
    assert audits == [{
        "timestamp": merged[0]["updated_at"],
        "student_id": "S-1",
        "exam_name": "FA1",
        "subject": "Maths",
        "old_marks": "10",
        "new_marks": "18",
        "previous_updated_by": "old-user",
        "changed_by": "teacher",
    }]


def test_local_exam_marks_use_a_separate_sidecar_file(tmp_path):
    adapter = LocalCSV(tmp_path / "students_data.csv")

    saved = adapter.save_exam_marks([{
        "academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Maths",
        "marks_obtained": 20, "max_marks": 25, "updated_by": "teacher",
    }])

    assert saved == 1
    assert not adapter.path.exists()
    assert adapter.path.with_suffix(".exam_marks.json").exists()
    assert adapter.exam_marks()[0]["marks_obtained"] == "20"


def test_google_exam_marks_creates_missing_worksheet_with_headers(monkeypatch):
    gspread = ModuleType("gspread")
    exceptions = ModuleType("gspread.exceptions")

    class WorksheetNotFound(Exception):
        pass

    exceptions.WorksheetNotFound = WorksheetNotFound
    gspread.exceptions = exceptions
    monkeypatch.setitem(sys.modules, "gspread", gspread)
    monkeypatch.setitem(sys.modules, "gspread.exceptions", exceptions)

    class Sheet:
        values = []

        def update(self, *, values, range_name, raw):
            assert range_name == "A1"
            assert raw is True
            self.values = values

        def get_all_values(self):
            return self.values

    class Book:
        def __init__(self):
            self.sheet = Sheet()
            self.created = []

        def add_worksheet(self, title, rows, cols):
            self.created.append((title, rows, cols))
            return self.sheet

    adapter = object.__new__(database.GoogleSheet)
    adapter.book = Book()
    monkeypatch.setattr(database, "_google_worksheet", lambda book, title: (_ for _ in ()).throw(WorksheetNotFound()))
    monkeypatch.setattr(database, "clear_google_sheet_read_cache", lambda: None)

    assert adapter.exam_marks() == []
    assert adapter.book.created == [(EXAM_MARKS_TITLE, 1000, len(EXAM_MARK_HEADERS))]
    assert adapter.book.sheet.values == [EXAM_MARK_HEADERS]


def test_teacher_login_accounts_supports_teacher_role():
    accounts = login_accounts({"TEACHER_USERNAME": "teach1", "TEACHER_PASSWORD": "secret"})
    assert accounts["teacher"] == ("teach1", "secret")


def test_admin_login_accounts_maps_to_admin_role():
    accounts = login_accounts({"ADMIN_USERNAME": "office", "ADMIN_PASSWORD": "secret"})
    assert accounts["admin"] == ("office", "secret")


def test_whatsapp_link_normalizes_and_encodes():
    link = build_whatsapp_link("9876543210", "Hello Parent & Student")
    assert link == "https://wa.me/919876543210?text=Hello%20Parent%20%26%20Student"


def test_student_academic_summary_handles_scores_and_empty_state():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Maths", "marks_obtained": "18", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "subject": "Maths", "marks_obtained": "10", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Science", "marks_obtained": "15", "max_marks": "25"},
    ]
    summary = student_academic_summary(records, student, "2026–27")
    assert round(summary["overall_percentage"], 1) == 57.3
    assert summary["strongest_subject"] == "Science"
    assert summary["attention_subject"] == "Maths"
    assert not summary["pivot"].empty
    empty = student_academic_summary([], student, "2026–27")
    assert empty["overall_percentage"] is None
    assert empty["pivot"].empty


def test_scorecard_message_groups_by_exam_and_orders_subjects_canonically():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "phone": "9000000001"}
    summary = {
        "download_rows": [
            {"exam_name": "FA2", "subject": "Computer Science", "marks_obtained": 18, "max_marks": 25},
            {"exam_name": "FA1", "subject": "Science", "marks_obtained": 9, "max_marks": 25},
            {"exam_name": "FA1", "subject": "Telugu", "marks_obtained": 24, "max_marks": 25},
            {"exam_name": "Project", "subject": "Hindi", "marks_obtained": 16, "max_marks": 25},
            {"exam_name": "FA2", "subject": "English", "marks_obtained": 20, "max_marks": 25},
        ]
    }
    message = build_scorecard_message(school_name="AVENUE SCHOOL", student=student, summary=summary)
    assert message.startswith("Dear Parent,\n*AVENUE SCHOOL* shares the academic scorecard")
    assert message.index("📌 *FA1*") < message.index("📌 *FA2*") < message.index("📌 *Project*")
    assert message.index("• Telugu: 24/25") < message.index("• Science: 9/25")
    assert "• Science: 9/25 ⚠️ (Needs Attention)" in message
    assert "*FA1 Total: 33/50 (66.0%)*" in message
    assert "*FA2 Total: 38/50 (76.0%)*" in message
    assert "*Project Total: 16/25 (64.0%)*" in message
    assert "• Grand Total: *87/125*" in message
    assert "• Overall Percentage: *69.6%*" in message
    assert message.endswith("*Principal, AVENUE SCHOOL*")


def test_teacher_profile_pivot_formats_obtained_over_max():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Maths", "marks_obtained": "25", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "subject": "Science", "marks_obtained": "9", "max_marks": "25"},
    ]
    summary = student_academic_summary(records, student, "2026–27")
    pivot = summary["pivot"]
    assert "FA1" in pivot.columns
    assert pivot.loc[pivot["subject"] == "Maths", "FA1"].iloc[0] == "25/25"


def test_student_360_subject_average_rank_and_grade_helpers():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "grade": "5", "section": "A", "subject": "Maths", "marks_obtained": "20", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "grade": "5", "section": "A", "subject": "Maths", "marks_obtained": "15", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "grade": "5", "section": "A", "subject": "Science", "marks_obtained": "10", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "grade": "5", "section": "A", "subject": "Science", "marks_obtained": "15", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-2", "grade": "5", "section": "A", "subject": "Maths", "marks_obtained": "24", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-2", "grade": "5", "section": "A", "subject": "Science", "marks_obtained": "20", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-3", "grade": "5", "section": "A", "subject": "Maths", "marks_obtained": "10", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-3", "grade": "5", "section": "A", "subject": "Science", "marks_obtained": "10", "max_marks": "25"},
    ]
    summary = student_academic_summary(records, student, "2026–27")

    subject_avg = summary["subject_avg"].set_index("subject")["percentage"].to_dict()
    assert round(subject_avg["Maths"], 1) == 70.0
    assert round(subject_avg["Science"], 1) == 50.0
    assert summary["class_rank"] == 2
    assert summary["class_size"] == 3
    assert round(summary["class_average_percentage"], 1) == 62.7
    assert grade_badge(92) == "A+"
    assert grade_badge(85) == "A"
    assert grade_badge(75) == "B"
    assert grade_badge(65) == "C"
    assert grade_badge(45) == "D"
    assert grade_badge(30) == "F"


def test_student_360_rank_is_scoped_to_grade_and_section_and_uses_section_average():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Maths", "marks_obtained": "20", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-2", "subject": "Maths", "marks_obtained": "25", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-3", "subject": "Maths", "marks_obtained": "15", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-4", "subject": "Maths", "marks_obtained": "25", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-4", "subject": "Science", "marks_obtained": "25", "max_marks": "25"},
    ]
    roster_students = [
        {"student_id": "S-1", "grade": "5", "section": "A"},
        {"student_id": "S-2", "grade": "5", "section": "A"},
        {"student_id": "S-3", "grade": "5", "section": "A"},
        {"student_id": "S-4", "grade": "5", "section": "B"},
        {"student_id": "S-5", "grade": "5", "section": "B"},
        {"student_id": "S-6", "grade": "5", "section": "B"},
    ]

    summary = student_academic_summary(records, student, "2026–27", roster_students=roster_students)

    assert summary["class_rank"] == 2
    assert summary["class_size"] == 3
    assert round(summary["class_average_percentage"], 1) == 80.0
    assert round(summary["overall_percentage"], 1) == 80.0


def test_student_360_rank_excludes_other_sections_and_orphans_for_class_b():
    student = {"student_id": "AV098", "name": "Student 98", "grade": "10", "section": "B", "parent": "Parent", "phone": "9000000000"}
    roster_students = [
        {"student_id": "AV096", "grade": "10", "section": "B"},
        {"student_id": "AV097", "grade": "10", "section": "B"},
        {"student_id": "AV098", "grade": "10", "section": "B"},
        {"student_id": "AV099", "grade": "10", "section": "B"},
        {"student_id": "AV100", "grade": "10", "section": "B"},
        {"student_id": "AV101", "grade": "10", "section": "B"},
        {"student_id": "AX001", "grade": "10", "section": "A"},
    ]
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AV096", "subject": "Maths", "marks_obtained": "95", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AV097", "subject": "Maths", "marks_obtained": "88", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AV098", "subject": "Maths", "marks_obtained": "92", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AV099", "subject": "Maths", "marks_obtained": "84", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AV100", "subject": "Maths", "marks_obtained": "90", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AV101", "subject": "Maths", "marks_obtained": "86", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "AX001", "subject": "Maths", "marks_obtained": "100", "max_marks": "100"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "ORPHAN-1", "subject": "Maths", "marks_obtained": "99", "max_marks": "100"},
    ]

    summary = student_academic_summary(records, student, "2026–27", roster_students=roster_students)

    assert summary["class_rank"] == 2
    assert summary["class_size"] == 6
    assert round(summary["class_average_percentage"], 1) == 89.2


def test_student_360_exec_metrics_text_uses_letter_grade_and_class_rank():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "grade": "5", "section": "A", "subject": "Maths", "marks_obtained": "24", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-2", "grade": "5", "section": "A", "subject": "Maths", "marks_obtained": "20", "max_marks": "25"},
    ]

    summary = student_academic_summary(records, student, "2026–27")
    assert grade_badge(summary["overall_percentage"]) == "A+"
    assert summary["class_rank"] == 1
    assert summary["class_size"] == 2
    assert round(summary["class_average_percentage"], 1) == 88.0


def test_student_360_scorecard_rows_are_canonical_and_use_obtained_over_max():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Science", "marks_obtained": "9", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Telugu", "marks_obtained": "24", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "subject": "Computer Science", "marks_obtained": "18", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "subject": "Hindi", "marks_obtained": "16", "max_marks": "25"},
    ]

    summary = student_academic_summary(records, student, "2026–27")
    assert list(summary["pivot"]["subject"]) == ["Telugu", "Hindi", "Science", "Computer Science"]
    assert summary["pivot"].loc[summary["pivot"]["subject"] == "Telugu", "FA1"].iloc[0] == "24/25"
    assert summary["pivot"].loc[summary["pivot"]["subject"] == "Science", "FA1"].iloc[0] == "9/25"
    assert round(summary["overall_percentage"], 1) == 67.0


def test_student_360_scorecard_rows_follow_canonical_subject_order_and_exam_cell_format():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "Computer Science", "marks_obtained": "18", "max_marks": "25"},
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "Science", "marks_obtained": "9", "max_marks": "25"},
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "Telugu", "marks_obtained": "24", "max_marks": "25"},
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "Hindi", "marks_obtained": "16", "max_marks": "25"},
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "English", "marks_obtained": "20", "max_marks": "25"},
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "Maths", "marks_obtained": "25", "max_marks": "25"},
        {"academic_year": "2026â€“27", "exam_name": "FA1", "student_id": "S-1", "subject": "Social", "marks_obtained": "22", "max_marks": "25"},
    ]

    summary = student_academic_summary(records, student, "2026â€“27")

    assert list(summary["pivot"]["subject"]) == ["Telugu", "Hindi", "English", "Maths", "Science", "Social", "Computer Science"]
    assert summary["pivot"].set_index("subject")["FA1"].to_dict() == {
        "Telugu": "24/25",
        "Hindi": "16/25",
        "English": "20/25",
        "Maths": "25/25",
        "Science": "9/25",
        "Social": "22/25",
        "Computer Science": "18/25",
    }
    assert summary["pivot"].loc[summary["pivot"]["subject"] == "Science", "FA1"].iloc[0] == "9/25"
    assert round(summary["overall_percentage"], 1) == 76.6


def test_student_360_subject_average_column_uses_subject_average_percentage():
    student = {"student_id": "S-1", "name": "Asha", "grade": "5", "section": "A", "parent": "Ravi", "phone": "9000000001"}
    records = [
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Telugu", "marks_obtained": "24", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "subject": "Telugu", "marks_obtained": "18", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA1", "student_id": "S-1", "subject": "Science", "marks_obtained": "9", "max_marks": "25"},
        {"academic_year": "2026–27", "exam_name": "FA2", "student_id": "S-1", "subject": "Science", "marks_obtained": "10", "max_marks": "25"},
    ]

    summary = student_academic_summary(records, student, "2026–27")
    display_rows = []
    for _, row in summary["pivot"].iterrows():
        subject_total = summary["subject_avg"].loc[summary["subject_avg"]["subject"] == row["subject"]]
        display_rows.append({
            "subject": row["subject"],
            "Subject Avg %": f"{subject_total.iloc[0]['percentage']:.1f}%" if not subject_total.empty else "—",
            "Status": "✅ On Track",
        })

    row_map = {row["subject"]: row for row in display_rows}
    assert row_map["Telugu"]["Subject Avg %"] == "84.0%"
    assert row_map["Science"]["Subject Avg %"] == "38.0%"


def test_subject_options_include_saved_custom_subjects_in_canonical_order():
    records = [
        {"subject": "Science"},
        {"subject": "Computer Science"},
        {"subject": "Telugu"},
        {"subject": "EVS"},
    ]

    assert subject_options(records) == [
        "Telugu", "Hindi", "English", "Maths", "Science", "Social", "Computer Science", "EVS",
    ]


def test_exam_lock_helper_distinguishes_locked_and_unlocked():
    locks = [{"academic_year": "2026–27", "exam_name": "FA1", "locked": True}]
    assert is_exam_locked(locks, "2026–27", "FA1")
    assert not is_exam_locked(locks, "2026–27", "FA2")


def test_mask_phone_keeps_teacher_parent_contact_private():
    assert mask_phone("9494079209") == "94940*****"