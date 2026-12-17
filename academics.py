"""Phase 2 Academics and Exam Analytics UI helpers."""
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import pandas as pd
import streamlit as st

import logger
from staff_auth import is_exam_locked, mask_phone, visible_classes_for_user, writable_subjects_for_user


DEFAULT_EXAMS = ("FA1", "FA2", "Quarterly", "Half-Yearly", "Annual")
DEFAULT_SUBJECTS = ("Maths", "Science", "Social", "Telugu", "Hindi", "English")
STANDARD_SUBJECT_ORDER = ["Telugu", "Hindi", "English", "Maths", "Science", "Social"]
EXAM_ORDER = ["FA1", "FA2", "Quarterly", "FA3", "FA4", "Half-Yearly", "Pre-Final", "Annual"]
DEFAULT_PROFILE_CUTOFF = 60
MOBILE_CSS = """
<style>
@media (max-width: 768px) {
  .stButton > button, .stDownloadButton > button, .stLinkButton > a { width: 100% !important; }
  [data-testid="stMetric"] { padding: 0.65rem !important; }
  [data-testid="stDataFrame"] { overflow-x: auto !important; }
  [data-testid="stVerticalBlock"] { gap: 0.5rem; }
  [data-testid="stColumn"] { min-width: 100% !important; flex: 1 1 100% !important; }
}
</style>
"""


def _number(value, default=Decimal("0")):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default


def exam_options(records):
    return list(dict.fromkeys([*DEFAULT_EXAMS, *sorted({r["exam_name"] for r in records if r.get("exam_name")})]))


def subject_options(records):
    custom_subjects = sorted({r["subject"] for r in records if r.get("subject") and r["subject"] not in STANDARD_SUBJECT_ORDER})
    return [*STANDARD_SUBJECT_ORDER, *custom_subjects]


def sorted_subjects(subjects):
    subject_set = {subject for subject in subjects if subject}
    ordered = [subject for subject in STANDARD_SUBJECT_ORDER if subject in subject_set]
    custom = sorted(subject_set - set(STANDARD_SUBJECT_ORDER))
    return [*ordered, *custom]


def _ordered_subject_frame(subjects):
    return pd.Categorical(subjects, categories=sorted_subjects(subjects), ordered=True)


def build_whatsapp_link(phone: str, message: str) -> str:
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) == 10:
        digits = "91" + digits
    encoded = quote(str(message), safe="", encoding="utf-8")
    return f"https://wa.me/{digits}?text={encoded}" if digits else ""


def build_scorecard_message(*, school_name, student, summary):
    lines = []
    total_obtained = 0.0
    total_max = 0.0
    rows = summary.get("download_rows", [])
    seen_exams = [row.get("exam_name") for row in rows if row.get("exam_name")]
    exam_names = [*dict.fromkeys([exam for exam in EXAM_ORDER if exam in seen_exams]),
                  *[exam for exam in seen_exams if exam not in EXAM_ORDER]]
    for exam_name in exam_names:
        exam_rows = [row for row in rows if row.get("exam_name") == exam_name]
        lines.append(f"📌 *{exam_name}*")
        exam_obtained = 0.0
        exam_max = 0.0
        subject_order = {subject: index for index, subject in enumerate(STANDARD_SUBJECT_ORDER)}
        ordered_rows = sorted(exam_rows, key=lambda row: (subject_order.get(row.get("subject"), len(STANDARD_SUBJECT_ORDER)), row.get("subject", "")))
        for row in ordered_rows:
            obtained = _safe_float(row.get("marks_obtained"))
            maximum = _safe_float(row.get("max_marks"))
            exam_obtained += obtained
            exam_max += maximum
            status = " ⚠️ (Needs Attention)" if maximum and (obtained / maximum) * 100 < DEFAULT_PROFILE_CUTOFF else ""
            lines.append(f"• {row.get('subject', 'Subject')}: {obtained:g}/{maximum:g}{status}")
        total_obtained += exam_obtained
        total_max += exam_max
        exam_pct = (exam_obtained / exam_max) * 100 if exam_max else 0.0
        lines.append(f"*{exam_name} Total: {exam_obtained:g}/{exam_max:g} ({exam_pct:.1f}%)*")
    overall_pct = (total_obtained / total_max) * 100 if total_max else 0.0
    return (
        f"Dear Parent,\n*{school_name}* shares the academic scorecard for *{student['name']} ({student['student_id']})* — "
        f"Class {student['grade']}, Section {student['section'] or '—'}.\n"
        + ("\n".join(lines) + "\n" if lines else "")
        + (
            "📊 *Overall Summary*\n"
            f"• Grand Total: *{total_obtained:g}/{total_max:g}*\n"
            f"• Overall Percentage: *{overall_pct:.1f}%*\n\n"
        )
        + f"Warm regards,\n*Principal, {school_name}*"
    )


def _safe_float(value):
    try:
        return float(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return 0.0


def _score_rows_for_student(records, student_id, academic_year):
    rows = [record for record in records if record.get("student_id") == student_id and record.get("academic_year") == academic_year]
    return rows


def student_academic_summary(records, student, academic_year, roster_students=None):
    rows = _score_rows_for_student(records, student["student_id"], academic_year)
    if not rows:
        return {"records": [], "pivot": pd.DataFrame(), "overall_percentage": None, "strongest_subject": None,
                "attention_subject": None, "exam_trend": pd.DataFrame(), "download_rows": []}
    frame = pd.DataFrame(rows)
    frame["marks_obtained"] = frame["marks_obtained"].map(_safe_float)
    frame["max_marks"] = frame["max_marks"].map(lambda value: _safe_float(value) or 1.0)
    frame["percentage"] = frame.apply(lambda row: (row["marks_obtained"] / row["max_marks"]) * 100 if row["max_marks"] else 0.0, axis=1)
    subject_totals = frame.groupby("subject", as_index=False).agg({"marks_obtained": "sum", "max_marks": "sum"})
    subject_totals["percentage"] = subject_totals.apply(
        lambda row: (row["marks_obtained"] / row["max_marks"]) * 100 if row["max_marks"] else 0.0,
        axis=1,
    )
    subject_totals["subject_order"] = _ordered_subject_frame(subject_totals["subject"])
    subject_avg = subject_totals.sort_values("subject_order").drop(columns=["subject_order"])
    exam_trend = frame.groupby("exam_name", as_index=False)["percentage"].mean()
    pivot = frame.groupby(["subject", "exam_name"], as_index=False).agg({"marks_obtained": "sum", "max_marks": "sum"})
    pivot["exam_value"] = pivot.apply(
        lambda row: f"{row['marks_obtained']:.0f}/{row['max_marks']:.0f}" if row["max_marks"] else "—",
        axis=1,
    )
    pivot = pivot.pivot(index="subject", columns="exam_name", values="exam_value")
    pivot = pivot.reindex(sorted_subjects(pivot.index.tolist()))
    pivot = pivot.reset_index()
    overall = float(frame["marks_obtained"].sum() / frame["max_marks"].sum() * 100) if frame["max_marks"].sum() else 0.0
    strongest = subject_avg.sort_values(["percentage", "subject"], ascending=[False, True]).iloc[0]["subject"] if not subject_avg.empty else None
    weakest = subject_avg.sort_values(["percentage", "subject"], ascending=[True, True]).iloc[0]["subject"] if not subject_avg.empty else None
    rank, class_size, class_average = _section_rank_and_average(records, student, academic_year, roster_students=roster_students)
    return {
        "records": rows,
        "pivot": pivot,
        "overall_percentage": overall,
        "strongest_subject": strongest,
        "attention_subject": weakest,
        "exam_trend": exam_trend,
        "download_rows": frame.to_dict("records"),
        "subject_avg": subject_avg,
        "raw": frame,
        "class_rank": rank,
        "class_size": class_size,
        "class_average_percentage": class_average,
    }


def grade_badge(percentage):
    if percentage is None:
        return "—"
    if percentage >= 90:
        return "A+"
    if percentage >= 80:
        return "A"
    if percentage >= 70:
        return "B"
    if percentage >= 60:
        return "C"
    if percentage >= 40:
        return "D"
    return "F"


def _section_rank_and_average(records, student, academic_year, roster_students=None):
    roster_students = roster_students or []
    roster_ids = {
        roster_student.get("student_id")
        for roster_student in roster_students
        if roster_student.get("student_id")
        and roster_student.get("grade") == student.get("grade")
        and roster_student.get("section") == student.get("section")
    }
    if student.get("student_id"):
        roster_ids.add(student.get("student_id"))
    if roster_students:
        same_section_rows = [
            record for record in records
            if record.get("academic_year") == academic_year
            and record.get("student_id") in roster_ids
        ]
    else:
        same_section_rows = [
            record for record in records
            if record.get("academic_year") == academic_year
            and record.get("student_id")
        ]
    if not same_section_rows:
        return None, None, None
    frame = pd.DataFrame(same_section_rows)
    frame["marks_obtained"] = frame["marks_obtained"].map(_safe_float)
    frame["max_marks"] = frame["max_marks"].map(lambda value: _safe_float(value) or 1.0)
    summary = frame.groupby("student_id", as_index=False).agg({"marks_obtained": "sum", "max_marks": "sum"})
    summary["overall_percentage"] = summary.apply(
        lambda row: (row["marks_obtained"] / row["max_marks"]) * 100 if row["max_marks"] else 0.0,
        axis=1,
    )
    summary = summary.sort_values(["overall_percentage", "student_id"], ascending=[False, True]).reset_index(drop=True)
    matching = summary.index[summary["student_id"] == student["student_id"]]
    rank = int(matching[0]) + 1 if len(matching) else None
    average = float(summary["overall_percentage"].mean()) if not summary.empty else None
    return rank, len(summary), average


def cutoff_rows(records, students, *, academic_year, exam_name, grade, section, subject, cutoff):
    """Join exam records to active students and return rows strictly below cutoff."""
    by_id = {student["student_id"]: student for student in students}
    rows = []
    evaluated = []
    for record in records:
        student = by_id.get(record.get("student_id"))
        if not student or (academic_year and record.get("academic_year") != academic_year):
            continue
        if record.get("exam_name") != exam_name or record.get("subject") != subject:
            continue
        if grade != "All" and student.get("grade") != str(grade):
            continue
        if section != "All" and student.get("section") != section:
            continue
        obtained = _number(record.get("marks_obtained"))
        maximum = _number(record.get("max_marks"))
        evaluated.append(obtained)
        if obtained < _number(cutoff):
            rows.append({
                "Student_ID": student["student_id"],
                "Student Name": student["name"],
                "Marks_Obtained": float(obtained),
                "Max_Marks": float(maximum),
                "Shortfall": float(_number(cutoff) - obtained),
                "Parent Phone": student["phone"],
            })
    return sorted(rows, key=lambda row: (row["Marks_Obtained"], row["Student Name"])), evaluated


def build_class_mark_records(edited_rows, *, academic_year, exam_name, subject, max_marks, updated_by):
    """Build storage records for nonblank entries in the bulk class mark editor."""
    records = []
    for row in edited_rows:
        marks = row.get("Marks_Obtained")
        if marks is None or str(marks).strip() == "":
            continue
        records.append({
            "academic_year": academic_year,
            "exam_name": exam_name,
            "student_id": str(row["Student_ID"]),
            "subject": subject,
            "marks_obtained": marks,
            "max_marks": max_marks,
            "updated_by": updated_by,
        })
    return records


def _default_max_marks(exam_name):
    return 25 if exam_name in ("FA1", "FA2") else 100


def render(register, students, brand, username, tenant):
    """Render the Academics module without altering fee-management state."""
    st.markdown(MOBILE_CSS, unsafe_allow_html=True)
    st.title("Academics & Exam Analytics")
    st.caption("Subject-wise review, bulk marks entry, and Student 360° performance analytics.")
    try:
        records = register.exam_marks()
    except Exception as error:
        logger.log_event("ERROR", "academics", "Could not load exam marks.", error_obj=error,
                         context=f"tenant={tenant}; exception={type(error).__name__}: {error}")
        st.error("Could not load Exam_Marks. Check Google Sheets access and try again.")
        return

    academic_year = brand["academic_year"]
    current_user = st.session_state.get("staff_record", {"username": username, "role": st.session_state.get("user_role")})
    current_role = str(current_user.get("role", st.session_state.get("user_role", ""))).lower()
    tabs = st.tabs(["🎯 Teacher Review & Cutoff Filter", "📝 Bulk Marks Entry", "🎓 Student 360° Profile"])
    grades = ["All", *sorted({student["grade"] for student in students}, key=int)]

    with tabs[0]:
        a, b, c, d, e = st.columns(5)
        exam_name = a.selectbox("Exam", exam_options(records), key="review-exam")
        grade = b.selectbox("Class", grades, key="review-class")
        eligible = [student for student in students if grade == "All" or student["grade"] == str(grade)]
        sections = sorted({student["section"] for student in eligible if student["section"]})
        section = c.selectbox("Section", ["All", *sections], key="review-section")
        subject = d.selectbox("Subject", subject_options(records), key="review-subject")
        cutoff = e.number_input("Cutoff Marks", min_value=0.0, value=15.0, step=1.0, key="review-cutoff")
        below, evaluated = cutoff_rows(
            records, students, academic_year=academic_year, exam_name=exam_name, grade=grade,
            section=section, subject=subject, cutoff=cutoff,
        )
        total = len(evaluated)
        average = sum(evaluated) / total if total else Decimal("0")
        kpi_a, kpi_b, kpi_c = st.columns(3)
        kpi_a.metric("Total Evaluated Students", total)
        kpi_b.metric("Below Cutoff Count", f"{len(below)} ({len(below) / total:.1%})" if total else "0 (0.0%)")
        kpi_c.metric("Class Average", f"{average:.2f}" if total else "—")
        st.subheader("Students below cutoff")
        if below:
            frame = pd.DataFrame(below)
            if not frame.empty and current_role != "teacher":
                frame["WhatsApp Alert"] = frame.apply(
                    lambda row: build_whatsapp_link(
                        row["Parent Phone"],
                        (
                            f"Dear Parent, this is a polite update from {brand['school_name']}. "
                            f"Your ward {row['Student Name']} ({row['Student_ID']}) in Class {grade} Section {section} "
                            f"scored {row['Marks_Obtained']:.0f} out of {row['Max_Marks']:.0f} in {exam_name} - {subject}."
                        ),
                    ), axis=1)
            if current_role == "teacher":
                frame["Parent Phone"] = frame["Parent Phone"].map(mask_phone)
            st.dataframe(frame, hide_index=True, use_container_width=True)
            if current_role != "teacher":
                st.download_button(
                    "Download teacher review CSV", frame.to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"{exam_name}-{subject}-below-cutoff.csv", mime="text/csv",
                )
        else:
            st.info("No evaluated students are below this cutoff for the selected filters.")

    with tabs[1]:
        a, b, c, d, e = st.columns(5)
        exam_name = a.selectbox("Exam Name", exam_options(records), key="entry-exam")
        class_options = [grade for grade in grades if grade != "All"]
        def _render_bulk_entry_body():
            if not class_options:
                st.info("Add students in Fee Management before entering marks.")
                return
            grade = b.selectbox("Class", class_options, key="entry-class")
            class_students = [student for student in students if student["grade"] == str(grade)]
            sections = sorted({student["section"] for student in class_students if student["section"]})
            if not sections:
                st.info("No sections are available for this class.")
                return
            section = c.selectbox("Section", sections, key="entry-section")
            writable_subjects = writable_subjects_for_user(current_user, f"{grade}-{section}", subject_options(records))
            if not writable_subjects:
                st.info("🔒 View-Only Access for this class")
                return
            if st.session_state.pop("_clear_custom_subject", False):
                st.session_state["entry-custom-subject"] = ""
            if "_next_entry_subject" in st.session_state:
                next_subj = st.session_state.pop("_next_entry_subject")
                if next_subj in writable_subjects:
                    st.session_state["entry-subject"] = next_subj
            subject = d.selectbox("Subject", writable_subjects, key="entry-subject")
            if len(writable_subjects) < len(subject_options(records)):
                st.caption(f"Write Access: {', '.join(writable_subjects)} | Other subjects view-only in Student 360°")
            locked_exams = register.load_locked_exams() if hasattr(register, "load_locked_exams") else []
            if is_exam_locked(locked_exams, academic_year, exam_name) and current_role == "teacher":
                st.error("🔒 This exam is locked by Principal (Read-Only)")
                return
            custom_subject = st.text_input(
                "Or enter a new subject (e.g., EVS, Computer Science)",
                placeholder="Leave blank to use selected subject",
                key="entry-custom-subject",
            ).strip()
            st.caption("Type a new subject name above, enter marks below, and click Save Class Marks to add it to this class.")
            if custom_subject:
                subject = custom_subject
                st.info(f"✨ Entering marks under new subject **{custom_subject}** (clear the box above to use the Subject dropdown).")
            max_marks = e.number_input("Max Marks", min_value=1.0, value=float(_default_max_marks(exam_name)), step=1.0,
                                       key=f"entry-max-{exam_name}")
            roster = [student for student in class_students if student["section"] == section]
            existing = {
                record["student_id"]: record for record in records
                if record.get("academic_year") == academic_year and record.get("exam_name") == exam_name
                and record.get("subject") == subject
            }
            editor_rows = [{
                "Student_ID": student["student_id"],
                "Student Name": student["name"],
                "Roll No": student["roll"],
                "Marks_Obtained": existing.get(student["student_id"], {}).get("marks_obtained", ""),
            } for student in sorted(roster, key=lambda student: int(student["roll"]))]
            edited = st.data_editor(
                pd.DataFrame(editor_rows), hide_index=True, use_container_width=True,
                disabled=["Student_ID", "Student Name", "Roll No"],
                column_config={"Marks_Obtained": st.column_config.NumberColumn("Marks Obtained", min_value=0.0,
                                                                                 max_value=float(max_marks), step=1.0)},
                key=f"marks-editor-{academic_year}-{exam_name}-{grade}-{section}-{subject}",
            )
            if st.button("Save Class Marks", type="primary"):
                try:
                    batch = build_class_mark_records(
                        edited.to_dict("records"), academic_year=academic_year, exam_name=exam_name,
                        subject=subject, max_marks=max_marks, updated_by=username,
                    )
                    if not batch:
                        st.warning("Enter at least one mark before saving.")
                    else:
                        st.success(register.save_exam_marks(batch))
                        if custom_subject:
                            st.session_state["_clear_custom_subject"] = True
                            st.session_state["_next_entry_subject"] = subject
                        st.rerun()
                except (TypeError, ValueError) as error:
                    st.error(str(error))
                except Exception as error:
                    logger.log_event("ERROR", "academics", "Could not save class marks.", error_obj=error,
                                     context=(f"tenant={tenant}; exam={exam_name}; class={grade}; section={section}; "
                                              f"exception={type(error).__name__}: {error}"))
                    st.error("Could not save marks. Check the connection and try again.")
        _render_bulk_entry_body()

        if current_role in {"admin", "developer"}:
            custom_list = [s for s in subject_options(records) if s not in STANDARD_SUBJECT_ORDER]
            with st.expander("🛠️ Manage Custom Subjects (Admin / Developer)", expanded=False):
                if not custom_list:
                    st.caption("No custom subjects added yet.")
                else:
                    target_custom = st.selectbox("Select Custom Subject", custom_list, key="manage-custom-subj")
                    col_ren, col_del = st.columns(2)
                    with col_ren:
                        renamed_val = st.text_input("Rename to", value=target_custom, key="rename-custom-val").strip()
                        if st.button("✏️ Rename Subject", key="btn-rename-subj"):
                            if hasattr(register, "rename_exam_subject"):
                                try:
                                    st.success(register.rename_exam_subject(target_custom, renamed_val, updated_by=username))
                                    st.rerun()
                                except Exception as err:
                                    st.error(str(err))
                    with col_del:
                        confirm_del = st.checkbox(f"Confirm deleting '{target_custom}' and all its marks", key="confirm-del-subj")
                        if st.button("🗑️ Delete Subject", key="btn-del-subj", disabled=not confirm_del):
                            if hasattr(register, "delete_exam_subject"):
                                try:
                                    st.success(register.delete_exam_subject(target_custom))
                                    st.rerun()
                                except Exception as err:
                                    st.error(str(err))

    with tabs[2]:
        st.subheader("Student 360° Executive Profile")
        cols = st.columns(3)
        filter_grade = cols[0].selectbox("Class", ["All", *sorted({student["grade"] for student in students}, key=int)], key="profile-class")
        filtered_students = [student for student in students if filter_grade == "All" or student["grade"] == str(filter_grade)]
        sections = sorted({student["section"] for student in filtered_students if student["section"]})
        filter_section = cols[1].selectbox("Section", ["All", *sections] if sections else ["All"], key="profile-section")
        profile_students = [student for student in filtered_students if filter_section == "All" or student["section"] == filter_section]
        student_map = {f"{student['student_id']} - {student['name']}": student for student in profile_students}
        selection = cols[2].selectbox("Student", ["Select student", *student_map], key="profile-student")
        if selection == "Select student":
            st.info("Choose a class, section, and student to view the 360° profile.")
            return
        student = student_map[selection]
        summary = student_academic_summary(records, student, academic_year, roster_students=profile_students)
        with st.container(border=True):
            left, right = st.columns([2, 1])
            left.markdown(f"### {student['name']}")
            left.write(f"**Student ID:** {student['student_id']}")
            left.write(f"**Class & Section:** {student['grade']} - {student['section'] or '—'}")
            left.write(f"**Parent Name:** {student['parent']}")
            left.write(f"**Parent Phone:** {mask_phone(student['phone']) if current_role == 'teacher' else student['phone']}")
            if current_role != "teacher":
                right.metric("Fee Status", "Paid" if _safe_float(student.get("balance")) <= 0 else "Balance Due")
                right.write(f"**Total Fee:** ₹{_safe_float(student.get('total_fee', 30000)):,.0f}")
                right.write(f"**Paid Amount:** ₹{_safe_float(student.get('paid', 25000)):,.0f}")
                right.write(f"**Balance Due:** ₹{_safe_float(student.get('balance', 5000)):,.0f}")
        if not summary["records"]:
            st.info("No exam records are available for this student yet.")
            return
        k1, k2, k3, k4 = st.columns(4)
        overall_pct = summary["overall_percentage"] or 0.0
        k1.metric("Overall Percentage", f"{overall_pct:.1f}%", f"Total: {summary['raw']['marks_obtained'].sum():.0f}/{summary['raw']['max_marks'].sum():.0f} • {grade_badge(overall_pct)}")
        class_rank = summary["class_rank"] or 0
        class_size = summary["class_size"] or 0
        class_average = summary["class_average_percentage"]
        delta = overall_pct - class_average if class_average is not None else 0.0
        k2.metric("Class Rank", f"{class_rank} / {class_size}" if class_rank and class_size else "—", f"{delta:+.1f}% vs Class Avg" if class_average is not None else None)
        strongest = summary["subject_avg"].sort_values(["percentage", "subject"], ascending=[False, True]).iloc[0] if not summary["subject_avg"].empty else None
        weakest = summary["subject_avg"].sort_values(["percentage", "subject"], ascending=[True, True]).iloc[0] if not summary["subject_avg"].empty else None
        k3.metric("Strongest Subject", strongest["subject"] if strongest is not None else "—", f"{strongest['percentage']:.1f}%" if strongest is not None else None)
        k4.metric("Subject Needing Attention", weakest["subject"] if weakest is not None else "—", f"{weakest['percentage']:.1f}%" if weakest is not None else None)
        pivot = summary["pivot"].copy()
        exam_columns = sorted({record.get("exam_name") for record in summary["download_rows"] if record.get("exam_name")})
        display_rows = []
        for _, row in pivot.iterrows():
            needs_attention = False
            display_row = {"subject": row["subject"]}
            for column in exam_columns:
                cell = row.get(column)
                if isinstance(cell, str) and "/" in cell:
                    obtained_text, maximum_text = cell.split("/", 1)
                    obtained = _safe_float(obtained_text)
                    maximum = _safe_float(maximum_text)
                    display_row[column] = cell
                    if maximum and (obtained / maximum) * 100 < DEFAULT_PROFILE_CUTOFF:
                        needs_attention = True
                else:
                    display_row[column] = "—"
            subject_total = summary["subject_avg"].loc[summary["subject_avg"]["subject"] == row["subject"]]
            display_row["Subject Avg %"] = f"{subject_total.iloc[0]['percentage']:.1f}%" if not subject_total.empty else "—"
            display_row["Status"] = "⚠️ Needs Attention" if needs_attention else "✅ On Track"
            display_rows.append(display_row)
        st.dataframe(pd.DataFrame(display_rows), hide_index=True, use_container_width=True)
        chart = summary["exam_trend"]
        if not chart.empty:
            st.caption("Exam trend by average percentage")
            for _, row in chart.iterrows():
                st.progress(min(max(float(row["percentage"]) / 100.0, 0.0), 1.0), text=f"{row['exam_name']}: {row['percentage']:.1f}%")
        download_frame = pd.DataFrame(summary["download_rows"])
        st.download_button("Download student scorecard CSV", download_frame.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{student['student_id']}-scorecard.csv", mime="text/csv")
        if current_role != "teacher" and st.button("📲 Send Full Scorecard on WhatsApp"):
            message = build_scorecard_message(school_name=brand["school_name"], student=student, summary=summary)
            st.link_button("Open WhatsApp", build_whatsapp_link(student["phone"], message))

    if st.session_state.get("user_role") in {"principal", "staff", "admin", "developer"}:
        with st.expander("🕵️ Marks Change Audit Log", expanded=False):
            try:
                audit_rows = register.marks_audit()
            except Exception as error:
                logger.log_event("ERROR", "academics", "Could not load marks audit log.", error_obj=error,
                                 context=f"tenant={tenant}")
                st.error("Could not load marks audit history.")
            else:
                if audit_rows:
                    st.dataframe(pd.DataFrame(audit_rows), hide_index=True, use_container_width=True)
                else:
                    st.info("No mark changes have been recorded yet.")