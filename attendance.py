"""Flexible biometric staff attendance parser, analytics, and Streamlit UI."""

from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any

import pandas as pd

import logger

DEFAULT_TIMINGS = {
    "start_time": "09:00",
    "late_grace_minutes": 10,
    "end_time": "16:30",
    "early_grace_minutes": 5,
}

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "staff_id": ("emp id", "emp_id", "emp code", "emp_code", "staff id", "staff_id", "employee id", "id", "code"),
    "staff_name": ("name", "staff name", "staff_name", "employee name", "emp name", "full name"),
    "date": ("date", "punch date", "attendance date", "day"),
    "punch_time": ("punch time", "punch_time", "time", "log time", "timestamp"),
    "direction": ("in/out", "in_out", "inout", "direction", "status", "type", "punch type", "mode"),
}


def can_upload_attendance(role: str) -> bool:
    return str(role or "").strip().lower() in {"admin", "principal", "developer"}


def can_view_attendance_reports(role: str) -> bool:
    return str(role or "").strip().lower() in {"principal", "developer"}


def _parse_hhmm(value: Any) -> dt_time | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, dt_time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, timedelta):
        total_seconds = int(value.total_seconds()) % (24 * 3600)
        return dt_time(total_seconds // 3600, (total_seconds % 3600) // 60)
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none", "-", "—"}:
        return None
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M:%S %p", "%I:%M%p", "%I:%M:%S%p"):
        try:
            return datetime.strptime(text.upper(), fmt).time().replace(second=0, microsecond=0)
        except ValueError:
            continue
    match = re.search(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*(AM|PM)?", text.upper())
    if match:
        hour, minute, ampm = int(match.group(1)), int(match.group(2)), match.group(3)
        if ampm == "PM" and hour < 12:
            hour += 12
        elif ampm == "AM" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return dt_time(hour, minute)
    return None


def _format_hhmm(value: dt_time | None) -> str:
    return value.strftime("%H:%M") if value is not None else ""


def _to_minutes(t: dt_time) -> int:
    return t.hour * 60 + t.minute


def _parse_date(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none"}:
        return ""
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    try:
        parsed = pd.to_datetime(text, dayfirst=True, errors="raise")
        return parsed.date().isoformat()
    except Exception:
        return ""


def _normalize_direction(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in {"in", "i", "entry", "check-in", "checkin", "in punch", "morning"}:
        return "in"
    if text in {"out", "o", "exit", "check-out", "checkout", "out punch", "evening"}:
        return "out"
    return ""


def detect_columns(columns: list[str]) -> dict[str, str]:
    """Guess standard biometric field mapping from uploaded spreadsheet headers."""
    normalized = {col: str(col).strip().lower() for col in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            match = next((col for col, norm in normalized.items() if norm == alias and col not in used), None)
            if match:
                mapping[field] = match
                used.add(match)
                break
        if field not in mapping:
            for alias in aliases:
                match = next((col for col, norm in normalized.items() if alias in norm and col not in used), None)
                if match:
                    mapping[field] = match
                    used.add(match)
                    break
    return mapping


def read_biometric_file(file_bytes: bytes, filename: str) -> pd.DataFrame:
    """Read an uploaded .xlsx, .xls, or .csv biometric export into a DataFrame."""
    lower = filename.lower()
    if lower.endswith(".csv"):
        return pd.read_csv(io.BytesIO(file_bytes))
    if lower.endswith((".xlsx", ".xlsm")):
        return pd.read_excel(io.BytesIO(file_bytes), engine="openpyxl")
    raise ValueError(f"Unsupported file type: {filename}. Upload .xlsx or .csv files.")


def aggregate_punch_rows(
    df: pd.DataFrame,
    column_map: dict[str, str],
    *,
    source_name: str = "",
    uploaded_by: str = "",
) -> list[dict[str, Any]]:
    """Collapse raw punch rows into one (date, staff_id) attendance record per day."""
    required = ("staff_id", "date", "punch_time")
    for field in required:
        if not column_map.get(field) or column_map[field] not in df.columns:
            raise ValueError(f"Missing required column mapping: {field}")

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for _, row in df.iterrows():
        staff_id = str(row.get(column_map["staff_id"], "")).strip()
        if not staff_id or staff_id.lower() in {"nan", "none"}:
            continue
        day_str = _parse_date(row.get(column_map["date"]))
        punch_t = _parse_hhmm(row.get(column_map["punch_time"]))
        if not day_str or punch_t is None:
            continue
        name_col = column_map.get("staff_name")
        staff_name = str(row.get(name_col, "")).strip() if name_col and name_col in df.columns else ""
        if staff_name.lower() in {"nan", "none"}:
            staff_name = ""
        dir_col = column_map.get("direction")
        direction = _normalize_direction(row.get(dir_col)) if dir_col and dir_col in df.columns else ""

        key = (day_str, staff_id.upper())
        entry = grouped.setdefault(
            key,
            {
                "date": day_str,
                "staff_id": staff_id.upper(),
                "staff_name": staff_name,
                "in_punches": [],
                "out_punches": [],
                "unknown_punches": [],
            },
        )
        if staff_name and not entry["staff_name"]:
            entry["staff_name"] = staff_name
        if direction == "in":
            entry["in_punches"].append(punch_t)
        elif direction == "out":
            entry["out_punches"].append(punch_t)
        else:
            entry["unknown_punches"].append(punch_t)

    results: list[dict[str, Any]] = []
    for entry in grouped.values():
        in_punches = list(entry["in_punches"])
        out_punches = list(entry["out_punches"])
        unknown = sorted(entry["unknown_punches"])
        if unknown:
            if not in_punches:
                in_punches.append(unknown[0])
                if len(unknown) > 1 and not out_punches:
                    out_punches.append(unknown[-1])
            elif not out_punches:
                out_punches.append(unknown[-1])
        in_time = _format_hhmm(min(in_punches)) if in_punches else ""
        out_time = _format_hhmm(max(out_punches)) if out_punches else ""
        results.append(
            {
                "date": entry["date"],
                "staff_id": entry["staff_id"],
                "staff_name": entry["staff_name"] or entry["staff_id"],
                "in_time": in_time,
                "out_time": out_time,
                "source_files": source_name,
                "uploaded_by": uploaded_by,
                "notes": "",
            }
        )
    return sorted(results, key=lambda r: (r["date"], r["staff_id"]))


def merge_daily_batches(batches: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Merge multiple uploaded daily files safely by (date, staff_id) without overwriting existing punches."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for batch in batches:
        for rec in batch:
            key = (str(rec["date"]).strip(), str(rec["staff_id"]).strip().upper())
            cur = merged.get(key)
            if not cur:
                merged[key] = dict(rec)
                continue
            if rec.get("staff_name") and not cur.get("staff_name"):
                cur["staff_name"] = rec["staff_name"]
            in_candidates = [t for t in (_parse_hhmm(cur.get("in_time")), _parse_hhmm(rec.get("in_time"))) if t is not None]
            out_candidates = [t for t in (_parse_hhmm(cur.get("out_time")), _parse_hhmm(rec.get("out_time"))) if t is not None]
            cur["in_time"] = _format_hhmm(min(in_candidates)) if in_candidates else ""
            cur["out_time"] = _format_hhmm(max(out_candidates)) if out_candidates else ""
            sources = [s.strip() for s in f"{cur.get('source_files', '')}, {rec.get('source_files', '')}".split(",") if s.strip()]
            cur["source_files"] = ", ".join(dict.fromkeys(sources))
            if rec.get("uploaded_by"):
                cur["uploaded_by"] = rec["uploaded_by"]
    return sorted(merged.values(), key=lambda r: (r["date"], r["staff_id"]))


def evaluate_attendance_record(record: dict[str, Any], timings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute late minutes, early exit minutes, duty hours, and clear status for one daily record."""
    cfg = {**DEFAULT_TIMINGS, **(timings or {})}
    start_t = _parse_hhmm(cfg["start_time"]) or dt_time(9, 0)
    end_t = _parse_hhmm(cfg["end_time"]) or dt_time(16, 30)
    late_grace = max(0, int(cfg["late_grace_minutes"]))
    early_grace = max(0, int(cfg["early_grace_minutes"]))

    in_t = _parse_hhmm(record.get("in_time"))
    out_t = _parse_hhmm(record.get("out_time"))

    late_mins = 0
    early_mins = 0
    duty_mins = 0
    statuses: list[str] = []

    if in_t is None and out_t is None:
        statuses.append("No Punch")
    elif in_t is None:
        statuses.append("Missing In Punch")
    else:
        diff_in = _to_minutes(in_t) - _to_minutes(start_t)
        if diff_in > late_grace:
            late_mins = diff_in
            statuses.append(f"Late +{late_mins}m")
        else:
            statuses.append("On Time")

    if in_t is not None and out_t is None:
        statuses.append("Missing Out Punch")
    elif out_t is not None:
        diff_out = _to_minutes(end_t) - _to_minutes(out_t)
        if diff_out > early_grace:
            early_mins = diff_out
            statuses.append(f"Early Exit -{early_mins}m")

    if in_t is not None and out_t is not None:
        duty_mins = max(0, _to_minutes(out_t) - _to_minutes(in_t))

    return {
        "Date": str(record.get("date", "")),
        "Emp ID": str(record.get("staff_id", "")),
        "Staff Name": str(record.get("staff_name") or record.get("staff_id", "")),
        "In Time": _format_hhmm(in_t) or "—",
        "Out Time": _format_hhmm(out_t) or "—",
        "Duty Hours": f"{duty_mins // 60}h {duty_mins % 60:02d}m" if duty_mins > 0 else "—",
        "Duty Minutes": duty_mins,
        "Late Mins": late_mins,
        "Early Exit Mins": early_mins,
        "Missing Punch": (in_t is None) != (out_t is None),
        "Status": " · ".join(statuses),
    }


def summarize_monthly_attendance(
    records: list[dict[str, Any]],
    *,
    month_prefix: str | None = None,
    timings: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Aggregate daily records into an All-Staff summary table plus per-staff detail rows."""
    filtered = [
        rec for rec in records
        if not month_prefix or str(rec.get("date", "")).startswith(month_prefix)
    ]
    by_staff: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in filtered:
        evaluated = evaluate_attendance_record(rec, timings)
        by_staff[evaluated["Emp ID"]].append(evaluated)

    summary_rows: list[dict[str, Any]] = []
    for emp_id, rows in sorted(by_staff.items()):
        rows.sort(key=lambda r: r["Date"])
        present = len(rows)
        late_days = sum(1 for r in rows if r["Late Mins"] > 0)
        on_time = sum(1 for r in rows if r["In Time"] != "—" and r["Late Mins"] == 0)
        early_days = sum(1 for r in rows if r["Early Exit Mins"] > 0)
        missing_punches = sum(1 for r in rows if r["Missing Punch"])
        total_late = sum(r["Late Mins"] for r in rows)
        total_early = sum(r["Early Exit Mins"] for r in rows)
        duty_days = [r["Duty Minutes"] for r in rows if r["Duty Minutes"] > 0]
        avg_duty_mins = sum(duty_days) / len(duty_days) if duty_days else 0.0

        # Flag health status for Principal quick scan
        if late_days >= 4 or total_late >= 60 or missing_punches >= 3:
            flag = "🔴 Needs Check-in"
        elif late_days >= 2 or early_days >= 2 or missing_punches >= 1:
            flag = "🟡 Watch"
        else:
            flag = "🟢 Good"

        summary_rows.append(
            {
                "Indicator": flag,
                "Emp ID": emp_id,
                "Staff Name": rows[-1]["Staff Name"],
                "Present Days": present,
                "On-Time Days": on_time,
                "Late Days": late_days,
                "Total Late Mins": total_late,
                "Early Exits": early_days,
                "Total Early Mins": total_early,
                "Missing Punches": missing_punches,
                "Avg Duty Hours": f"{int(avg_duty_mins) // 60}h {int(avg_duty_mins) % 60:02d}m" if avg_duty_mins > 0 else "—",
                "_avg_duty_mins": avg_duty_mins,
            }
        )
    return summary_rows, dict(by_staff)


def build_meeting_summary_text(staff_name: str, emp_id: str, month_label: str, rows: list[dict[str, Any]]) -> str:
    """Create a concise copy-paste meeting brief for the Principal."""
    present = len(rows)
    late_rows = [r for r in rows if r["Late Mins"] > 0]
    early_rows = [r for r in rows if r["Early Exit Mins"] > 0]
    missing_rows = [r for r in rows if r["Missing Punch"]]
    on_time = sum(1 for r in rows if r["In Time"] != "—" and r["Late Mins"] == 0)
    lines = [
        f"Staff Attendance Summary — {staff_name} ({emp_id}) | {month_label}",
        f"Present: {present} days | On-Time: {on_time} days | Late: {len(late_rows)} days ({sum(r['Late Mins'] for r in late_rows)} mins)",
        f"Early Exits: {len(early_rows)} days ({sum(r['Early Exit Mins'] for r in early_rows)} mins) | Missing Punches: {len(missing_rows)}",
    ]
    if late_rows:
        lines.append("Late Dates: " + ", ".join(f"{r['Date']} ({r['In Time']}, +{r['Late Mins']}m)" for r in late_rows))
    if early_rows:
        lines.append("Early Exit Dates: " + ", ".join(f"{r['Date']} ({r['Out Time']}, -{r['Early Exit Mins']}m)" for r in early_rows))
    if missing_rows:
        lines.append("Missing Punch Dates: " + ", ".join(f"{r['Date']} ({r['Status']})" for r in missing_rows))
    return "\n".join(lines)


def build_sample_biometric_excel(sample_type: str = "combined") -> bytes:
    """Generate downloadable sample biometric .xlsx files with Emp ID, Name, Date, Punch Time, In/Out."""
    base_rows = [
        ("EMP01", "Lakshmi Devi", "2026-12-15", "08:55", "IN"),
        ("EMP01", "Lakshmi Devi", "2026-12-15", "16:35", "OUT"),
        ("EMP02", "Ravi Kumar", "2026-12-15", "09:18", "IN"),
        ("EMP02", "Ravi Kumar", "2026-12-15", "16:30", "OUT"),
        ("EMP03", "Sita Mahalakshmi", "2026-12-15", "09:05", "IN"),
        ("EMP03", "Sita Mahalakshmi", "2026-12-15", "16:10", "OUT"),
        ("EMP04", "Naresh Babu", "2026-12-15", "09:00", "IN"),
        ("EMP01", "Lakshmi Devi", "2026-12-16", "08:58", "IN"),
        ("EMP01", "Lakshmi Devi", "2026-12-16", "16:40", "OUT"),
        ("EMP02", "Ravi Kumar", "2026-12-16", "09:25", "IN"),
        ("EMP02", "Ravi Kumar", "2026-12-16", "16:32", "OUT"),
        ("EMP03", "Sita Mahalakshmi", "2026-12-16", "09:02", "IN"),
        ("EMP03", "Sita Mahalakshmi", "2026-12-16", "16:30", "OUT"),
    ]
    if sample_type == "in":
        base_rows = [r for r in base_rows if r[4] == "IN"]
    elif sample_type == "out":
        base_rows = [r for r in base_rows if r[4] == "OUT"]
    df = pd.DataFrame(base_rows, columns=["Emp ID", "Name", "Date", "Punch Time", "In/Out"])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Biometric")
    return buf.getvalue()


def render(staff_repo, user_role: str, username: str, tenant: str, brand: dict[str, Any] | None = None) -> None:
    """Render Staff Biometric Attendance module with strict admin/principal role separation."""
    import streamlit as st

    role_norm = str(user_role or "").strip().lower()
    if not can_upload_attendance(role_norm):
        st.error("Access restricted. Staff Attendance is available to Admin, Principal, and Developer accounts only.")
        return

    show_reports = can_view_attendance_reports(role_norm)
    st.title("🕒 Staff Biometric Attendance")
    if show_reports:
        st.caption("Upload daily/bulk biometric Excel files and review consolidated staff punctuality & duty hours.")
        tab_upload, tab_overview, tab_detail = st.tabs(
            ["📤 Upload Biometric Excel", "📊 All-Staff Monthly Overview", "👤 Individual Staff Deep-Dive"]
        )
    else:
        st.caption("Upload daily or bulk biometric In/Out Excel files. Monthly reports are visible to Principal only.")
        tab_upload = st.container()
        tab_overview = None
        tab_detail = None

    with tab_upload:
        st.subheader("Upload Biometric Excel / CSV")
        sc1, sc2, sc3 = st.columns(3)
        sc1.download_button(
            "Sample Combined Excel",
            data=build_sample_biometric_excel("combined"),
            file_name="sample_biometric_combined.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        sc2.download_button(
            "Sample Morning IN Excel",
            data=build_sample_biometric_excel("in"),
            file_name="sample_biometric_in.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        sc3.download_button(
            "Sample Evening OUT Excel",
            data=build_sample_biometric_excel("out"),
            file_name="sample_biometric_out.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        uploaded_files = st.file_uploader(
            "Select one or more biometric files (.xlsx or .csv)",
            type=["xlsx", "xlsm", "csv"],
            accept_multiple_files=True,
            key="bio-attendance-uploader",
        )
        if uploaded_files:
            try:
                first_df = read_biometric_file(uploaded_files[0].getvalue(), uploaded_files[0].name)
                cols = list(first_df.columns)
                guessed = detect_columns(cols)
                st.markdown("**Confirm column mapping** (auto-detected from the first file):")
                m_cols = st.columns(5)
                col_choices = ["(Not in file)", *cols]

                def _idx(field: str) -> int:
                    g = guessed.get(field)
                    return col_choices.index(g) if g in col_choices else 0

                map_id = m_cols[0].selectbox("Emp ID", col_choices, index=_idx("staff_id"), key="att-map-id")
                map_name = m_cols[1].selectbox("Name", col_choices, index=_idx("staff_name"), key="att-map-name")
                map_date = m_cols[2].selectbox("Date", col_choices, index=_idx("date"), key="att-map-date")
                map_time = m_cols[3].selectbox("Punch Time", col_choices, index=_idx("punch_time"), key="att-map-time")
                map_dir = m_cols[4].selectbox("In/Out (optional)", col_choices, index=_idx("direction"), key="att-map-dir")

                col_map = {
                    "staff_id": "" if map_id == "(Not in file)" else map_id,
                    "staff_name": "" if map_name == "(Not in file)" else map_name,
                    "date": "" if map_date == "(Not in file)" else map_date,
                    "punch_time": "" if map_time == "(Not in file)" else map_time,
                    "direction": "" if map_dir == "(Not in file)" else map_dir,
                }
                batches = []
                for uf in uploaded_files:
                    df_u = read_biometric_file(uf.getvalue(), uf.name)
                    batches.append(
                        aggregate_punch_rows(df_u, col_map, source_name=uf.name, uploaded_by=username)
                    )
                merged_preview = merge_daily_batches(batches)
                st.info(f"Ready to merge **{len(merged_preview)}** staff-day records from **{len(uploaded_files)}** file(s). Duplicate `(Date, Emp ID)` entries will safely merge without duplicating.")
                st.dataframe(pd.DataFrame(merged_preview), hide_index=True, use_container_width=True)
                if st.button("Save Attendance Records", type="primary", key="btn-save-attendance"):
                    saved_count = staff_repo.upsert_staff_attendance(merged_preview)
                    st.success(f"Saved/updated {saved_count} staff attendance records safely.")
            except Exception as error:
                logger.log_event("ERROR", "attendance", "Failed to process biometric upload.", error_obj=error,
                                 context=f"tenant={tenant}; exception={type(error).__name__}: {error}")
                st.error(f"Could not process file: {error}")

    if not show_reports:
        return

    with tab_overview:
        with st.expander("⚙️ School Timings & Grace Period (Flexible Settings)", expanded=False):
            tc1, tc2, tc3, tc4 = st.columns(4)
            start_val = tc1.text_input("School Start Time (HH:MM)", value=st.session_state.get("att_start_time", DEFAULT_TIMINGS["start_time"]), key="att_start_time")
            late_grace_val = tc2.number_input("Late Grace (mins)", min_value=0, max_value=60, value=int(st.session_state.get("att_late_grace", DEFAULT_TIMINGS["late_grace_minutes"])), key="att_late_grace")
            end_val = tc3.text_input("School End Time (HH:MM)", value=st.session_state.get("att_end_time", DEFAULT_TIMINGS["end_time"]), key="att_end_time")
            early_grace_val = tc4.number_input("Early Exit Grace (mins)", min_value=0, max_value=60, value=int(st.session_state.get("att_early_grace", DEFAULT_TIMINGS["early_grace_minutes"])), key="att_early_grace")
        timings = {
            "start_time": start_val,
            "late_grace_minutes": int(late_grace_val),
            "end_time": end_val,
            "early_grace_minutes": int(early_grace_val),
        }
        all_records = staff_repo.load_staff_attendance()
        if not all_records:
            st.info("No staff attendance records uploaded yet. Use the Upload Biometric Excel tab to upload daily or sample files.")
        else:
            months = sorted({str(r.get("date", ""))[:7] for r in all_records if len(str(r.get("date", ""))) >= 7}, reverse=True)
            selected_month = st.selectbox("Select Month", months, key="att-month-select")
            summary_rows, by_staff = summarize_monthly_attendance(all_records, month_prefix=selected_month, timings=timings)
            sort_choice = st.selectbox(
                "Sort by",
                ["Late Days (High → Low)", "Total Late Mins (High → Low)", "Avg Duty Hours (High → Low)", "Staff Name (A → Z)"],
                key="att-sort-by",
            )
            if sort_choice == "Late Days (High → Low)":
                summary_rows.sort(key=lambda r: (r["Late Days"], r["Total Late Mins"]), reverse=True)
            elif sort_choice == "Total Late Mins (High → Low)":
                summary_rows.sort(key=lambda r: r["Total Late Mins"], reverse=True)
            elif sort_choice == "Avg Duty Hours (High → Low)":
                summary_rows.sort(key=lambda r: r["_avg_duty_mins"], reverse=True)
            else:
                summary_rows.sort(key=lambda r: r["Staff Name"].lower())

            k1, k2, k3, k4 = st.columns(4)
            k1.metric("Staff Tracked", len(summary_rows))
            k2.metric("Total Late Days", sum(r["Late Days"] for r in summary_rows))
            k3.metric("Total Early Exits", sum(r["Early Exits"] for r in summary_rows))
            k4.metric("Missing Punches", sum(r["Missing Punches"] for r in summary_rows))

            display_rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in summary_rows]
            st.dataframe(pd.DataFrame(display_rows), hide_index=True, use_container_width=True)
            st.download_button(
                "Download Monthly Overview CSV",
                data=pd.DataFrame(display_rows).to_csv(index=False).encode("utf-8-sig"),
                file_name=f"staff_attendance_{selected_month}.csv",
                mime="text/csv",
                key="btn-dl-att-overview",
            )

    with tab_detail:
        all_records = staff_repo.load_staff_attendance()
        if not all_records:
            st.info("No attendance records available yet.")
        else:
            months = sorted({str(r.get("date", ""))[:7] for r in all_records if len(str(r.get("date", ""))) >= 7}, reverse=True)
            sel_month = st.selectbox("Month", months, key="att-detail-month")
            timings = {
                "start_time": st.session_state.get("att_start_time", DEFAULT_TIMINGS["start_time"]),
                "late_grace_minutes": int(st.session_state.get("att_late_grace", DEFAULT_TIMINGS["late_grace_minutes"])),
                "end_time": st.session_state.get("att_end_time", DEFAULT_TIMINGS["end_time"]),
                "early_grace_minutes": int(st.session_state.get("att_early_grace", DEFAULT_TIMINGS["early_grace_minutes"])),
            }
            summary_rows, by_staff = summarize_monthly_attendance(all_records, month_prefix=sel_month, timings=timings)
            staff_options = {f"{r['Staff Name']} ({r['Emp ID']})": r["Emp ID"] for r in summary_rows}
            if staff_options:
                chosen_label = st.selectbox("Select Staff Member", list(staff_options), key="att-detail-staff")
                emp_id = staff_options[chosen_label]
                staff_rows = by_staff[emp_id]
                staff_summary = next(r for r in summary_rows if r["Emp ID"] == emp_id)

                dk1, dk2, dk3, dk4 = st.columns(4)
                dk1.metric("On-Time Days", f"{staff_summary['On-Time Days']} / {staff_summary['Present Days']}")
                dk2.metric("Late Days", f"{staff_summary['Late Days']} ({staff_summary['Total Late Mins']}m)")
                dk3.metric("Early Exits", f"{staff_summary['Early Exits']} ({staff_summary['Total Early Mins']}m)")
                dk4.metric("Avg Duty Hours", staff_summary["Avg Duty Hours"])

                detail_cols = ["Date", "In Time", "Out Time", "Duty Hours", "Status"]
                st.dataframe(pd.DataFrame(staff_rows)[detail_cols], hide_index=True, use_container_width=True)

                brief = build_meeting_summary_text(staff_summary["Staff Name"], emp_id, sel_month, staff_rows)
                st.subheader("One-Click Meeting Summary")
                st.text_area("Copy for staff discussion", value=brief, height=130, key="att-meeting-brief")
                st.download_button(
                    "Download Staff CSV",
                    data=pd.DataFrame(staff_rows)[detail_cols].to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"{emp_id}_{sel_month}_attendance.csv",
                    mime="text/csv",
                    key="btn-dl-att-detail",
                )
