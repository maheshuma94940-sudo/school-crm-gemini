import hashlib
import hmac
import json
import time
import uuid
import requests
import re
from datetime import date
from html import escape
from urllib.parse import quote

import streamlit as st

from config import load_config, login_accounts, tenant_configs
from database import FIELDS, KEYS, PAYMENT_MODES, THEMES, IMPORT_FIELDS, connect, money
from tools import export_register
import logger
import pandas as pd

from staff_auth import change_staff_pin, hash_pin, authenticate_staff
from storage import EXAM_LOCKS_HEADERS, get_storage_repository

st.set_page_config(page_title="School fee portal", page_icon="🎓", layout="wide")
try:
    base = load_config(st.secrets.to_dict())
except FileNotFoundError:
    base = load_config()
try:
    schools = tenant_configs(base)
except (ValueError, TypeError, AttributeError):
    st.error("Check the school configuration in deployment settings.")
    st.stop()
if st.session_state.get("authenticated"):
    tenant = st.session_state.get("tenant", "default")
    if tenant not in schools:
        st.session_state.clear()
        st.rerun()
elif len(schools) > 1:
    tenant = st.selectbox("School", list(schools))
else:
    tenant = next(iter(schools))
settings = schools[tenant]
staff_repo = get_storage_repository(settings)

MOBILE_CSS = """
<style>
@media (max-width: 768px) {
  .stButton > button, .stDownloadButton > button, .stLinkButton > a { width: 100% !important; }
  [data-testid="stMetric"] { padding: 0.65rem !important; }
  [data-testid="stDataFrame"] { overflow-x: auto !important; }
  [data-testid="stColumn"] { min-width: 100% !important; flex: 1 1 100% !important; }
}
</style>
"""


def login():
    accounts = login_accounts(settings)
    if not accounts:
        st.warning("Configure a complete ADMIN or PRINCIPAL username and password in .env or Streamlit secrets.")
        st.stop()
    account = accounts.get(st.session_state.get("user_role"))
    if not st.session_state.get("authenticated"):
        with st.container(border=True):
            st.title("School portal sign in")
            locked_until = st.session_state.get("locked_until", 0)
            remaining = int(locked_until-time.time()) + 1 if locked_until > time.time() else 0
            if remaining:
                minutes, seconds = divmod(remaining, 60)
                st.warning(f"Five failed attempts. Try again in {minutes}:{seconds:02d}.")
                st.button("Check remaining time")
            elif locked_until:
                st.session_state.pop("locked_until")
                st.session_state.failed_attempts = 0
            with st.form("login", clear_on_submit=True):
                user = st.text_input("Username", disabled=bool(remaining))
                secret = st.text_input("Password / PIN", type="password", disabled=bool(remaining))
                if st.form_submit_button("Sign in", type="primary", disabled=bool(remaining)) and not remaining:
                    user_norm = user.strip().lower()
                    for role, (expected, password) in accounts.items():
                        user_ok = hmac.compare_digest(user_norm.encode(), expected.strip().lower().encode())
                        pass_ok = hmac.compare_digest(secret.encode(), password.encode())
                        if user_ok and pass_ok:
                            st.session_state.clear()
                            st.session_state.update(authenticated=True, username=expected.strip().lower(), user_role=role, tenant=tenant)
                            st.rerun()
                    staff_records = staff_repo.load_staff_logins()
                    ok, staff_record, message = authenticate_staff(user_norm, secret, staff_records, st.session_state.setdefault("failed_staff_attempts", {}))
                    if ok and staff_record:
                        st.session_state.clear()
                        st.session_state.update(
                            authenticated=True,
                            username=staff_record["username"],
                            user_role=str(staff_record.get("role") or "staff").lower(),
                            tenant=tenant,
                            staff_record=staff_record,
                        )
                        st.rerun()
                    st.session_state.failed_attempts = st.session_state.get("failed_attempts",0) + 1
                    if st.session_state.failed_attempts >= 5:
                        st.session_state.locked_until = time.time() + 300
                        st.rerun()
                    st.error("Incorrect username or password.")
        st.stop()


login()
user_role = st.session_state.get("user_role", "")
username = st.session_state.get("username", "")
if not st.session_state.get("authenticated") or not user_role:
    st.stop()
developer = user_role == "developer"
principal = developer or user_role in {"principal", "admin"}
teacher = user_role == "teacher"
staff_record = st.session_state.get("staff_record") or {}
sidebar_label = staff_record.get("full_name") or username or "User"
st.sidebar.text(sidebar_label)
st.sidebar.markdown(f":{dict(admin='green', principal='orange', developer='violet', teacher='blue', staff='blue').get(user_role, 'blue')}-badge[{user_role.title()}]")
must_change_pin_flag = teacher and staff_record and str(staff_record.get("must_change_pin", "")).strip().lower() in {"1", "true", "yes", "y", "on"}
if teacher and staff_record:
    with st.sidebar.expander("🔑 Change PIN"):
        with st.form("change-pin"):
            current_pin = st.text_input("Current PIN", type="password")
            new_pin = st.text_input("New 6-digit PIN", type="password")
            confirm_pin = st.text_input("Confirm new 6-digit PIN", type="password")
            if st.form_submit_button("Update PIN"):
                try:
                    pin_hash, must_change_pin = change_staff_pin(current_pin, new_pin, confirm_pin, staff_record)
                    updated = staff_repo.update_staff_member(staff_record["staff_id"], {"pin_hash": pin_hash, "must_change_pin": must_change_pin})
                    st.session_state.staff_record = updated
                    st.success("PIN updated successfully.")
                    st.rerun()
                except Exception as error:
                    st.error(str(error))
if developer:
    with st.sidebar.expander("Admin tools"):
        if st.button("Test System Log"):
            logger.log_event("INFO", "app", "Manual test log from Admin UI")
            st.toast("Log sent to System_Logs!")
if st.sidebar.button("Sign out"):
    st.session_state.clear()
    st.rerun()
if must_change_pin_flag:
    st.title("Mandatory PIN Change")
    st.warning("For security, please change your temporary 6-digit PIN before accessing any module.")
    with st.form("forced-change-pin"):
        cur_pin = st.text_input("Current Temporary PIN", type="password")
        new_pin_f = st.text_input("New 6-digit PIN", type="password")
        confirm_pin_f = st.text_input("Confirm new 6-digit PIN", type="password")
        if st.form_submit_button("Update PIN & Continue", type="primary"):
            try:
                pin_hash, must_change_pin = change_staff_pin(cur_pin, new_pin_f, confirm_pin_f, staff_record)
                updated = staff_repo.update_staff_member(staff_record["staff_id"], {"pin_hash": pin_hash, "must_change_pin": must_change_pin})
                st.session_state.staff_record = updated
                st.success("PIN updated successfully!")
                st.rerun()
            except Exception as error:
                st.error(str(error))
    st.stop()
try:
    register, warning = connect(settings, "staff" if st.session_state.user_role == "admin" else st.session_state.user_role)
    brand = register.school_settings(settings.get("SCHOOL_NAME"))
    module_options = ["📚 Academics & Exam Analytics"] if teacher else ["💰 Fee Management", "📚 Academics & Exam Analytics"]
    if principal:
        module_options.append("👥 Staff & Access Control")
        module_options.append("🕒 Staff Attendance")
    if st.session_state.get("active_module") not in module_options:
        st.session_state.active_module = module_options[0]
    module = st.sidebar.radio("Module", module_options, key="active_module")
    if module == "📚 Academics & Exam Analytics":
        from academics import render as render_academics
        try:
            render_academics(register, register.students(), brand, username, tenant)
        except Exception as error:
            logger.log_event("ERROR", "app", "Could not open the Academics module.", error_obj=error,
                             context=f"tenant={tenant}")
            st.error("Could not open Academics & Exam Analytics. Check the register and reload.")
        st.stop()
    if module == "🕒 Staff Attendance" and principal:
        from attendance import render as render_attendance
        try:
            render_attendance(staff_repo, user_role, username, tenant, brand)
        except Exception as error:
            logger.log_event("ERROR", "app", "Could not open Staff Attendance.", error_obj=error,
                             context=f"tenant={tenant}; exception={type(error).__name__}: {error}")
            st.error(f"Could not open Staff Attendance: {type(error).__name__}: {error}")
        st.stop()
    if module == "👥 Staff & Access Control" and principal:
        st.title("Staff & Access Control")
        try:
            all_staff = staff_repo.load_staff_logins()
            all_classes = [f"{row['grade']}-{row['section']}" for row in register.students() if row.get("section")]
            class_options = sorted(dict.fromkeys(all_classes))
            from academics import subject_options as _get_subject_options
            subject_options = sorted(dict.fromkeys(_get_subject_options(register.exam_marks())))
            st.subheader("Create New Teacher Login")
            with st.form("create-teacher-login", clear_on_submit=True):
                full_name = st.text_input("Full Name")
                username = st.text_input("Username").strip().lower()
                temp_pin = st.text_input("Temporary PIN", type="password")
                assigned_classes = st.multiselect("Assigned Classes", [*class_options, "ALL"])
                assigned_subjects = st.multiselect("Assigned Subjects", [*subject_options, "ALL"])
                read_all_classes = st.checkbox("Allow Read-Only Access to Other Classes", value=False)
                if st.form_submit_button("Create Teacher Login", type="primary"):
                    if any(str(row.get("username", "")).strip().lower() == username for row in all_staff):
                        st.error("Username already exists.")
                    else:
                        try:
                            record = staff_repo.save_staff_member({
                                "staff_id": f"STF-{uuid.uuid4().hex[:8].upper()}",
                                "username": username,
                                "full_name": full_name,
                                "pin_hash": hash_pin(temp_pin),
                                "must_change_pin": True,
                                "role": "Teacher",
                                "assigned_classes": assigned_classes,
                                "assigned_subjects": assigned_subjects,
                                "read_all_classes": read_all_classes,
                                "status": "Active",
                            })
                            st.success(f"Created staff login for {record['full_name']}.")
                        except Exception as error:
                            st.error(str(error))
            st.subheader("Manage Existing Staff")
            if all_staff:
                st.dataframe(pd.DataFrame([{k: v for k, v in row.items() if k != 'pin_hash'} for row in all_staff]), hide_index=True, use_container_width=True)
                staff_map = {f"{row['full_name']} · {row['username']} · {row['status']}": row for row in all_staff}
                selected_staff = st.selectbox("Select staff member", ["Select staff", *staff_map], key="staff-admin-select")
                if selected_staff != "Select staff":
                    record = staff_map[selected_staff]
                    with st.form(f"edit-staff-{record['staff_id']}"):
                        edit_classes = st.multiselect("Assigned Classes", [*class_options, "ALL"], default=[item.strip() for item in str(record.get("assigned_classes", "")).split(",") if item.strip()])
                        edit_subjects = st.multiselect("Assigned Subjects", [*subject_options, "ALL"], default=[item.strip() for item in str(record.get("assigned_subjects", "")).split(",") if item.strip()])
                        edit_read_all = st.checkbox("Allow Read-Only Access to Other Classes", value=bool(record.get("read_all_classes")))
                        if st.form_submit_button("Save Staff Access"):
                            staff_repo.update_staff_member(record["staff_id"], {
                                "assigned_classes": edit_classes,
                                "assigned_subjects": edit_subjects,
                                "read_all_classes": edit_read_all,
                            })
                            st.success("Staff access updated.")
                    reset_pin = st.text_input("New Temporary PIN", type="password", key=f"reset-pin-{record['staff_id']}")
                    if st.button("Reset PIN", key=f"reset-{record['staff_id']}"):
                        staff_repo.update_staff_member(record["staff_id"], {"pin_hash": hash_pin(reset_pin), "must_change_pin": True})
                        st.success("PIN reset.")
                    toggle_status = "Revoked" if str(record.get("status", "")).lower() == "active" else "Active"
                    if st.button(f"Set {toggle_status}", key=f"status-{record['staff_id']}"):
                        staff_repo.update_staff_member(record["staff_id"], {"status": toggle_status})
                        st.success(f"Staff status set to {toggle_status}.")
            st.subheader("Exam Lock / Freeze")
            with st.form("exam-locks"):
                year = st.text_input("Academic Year", value=brand["academic_year"])
                locks = staff_repo.load_locked_exams()
                lock_map = {(row["academic_year"], row["exam_name"]): bool(row.get("locked")) for row in locks}
                for exam in ["FA1", "FA2", "Quarterly", "FA3", "FA4", "Half-Yearly", "Pre-Final", "Annual"]:
                    checked = lock_map.get((year, exam), False)
                    if st.checkbox(f"Lock {exam}", value=checked, key=f"lock-{exam}"):
                        pass
                if st.form_submit_button("Save Exam Locks"):
                    updated_by = st.session_state.username
                    for exam in ["FA1", "FA2", "Quarterly", "FA3", "FA4", "Half-Yearly", "Pre-Final", "Annual"]:
                        locked = st.session_state.get(f"lock-{exam}", False)
                        staff_repo.set_exam_locked(year, exam, locked, updated_by)
                    st.success("Exam locks updated.")
        except Exception as error:
            logger.log_event("ERROR", "app", "Could not open Staff & Access Control.", error_obj=error,
                             context=f"tenant={tenant}; exception={type(error).__name__}: {error}")
            st.error(f"Could not open Staff & Access Control: {type(error).__name__}: {error}")
        st.stop()
    pages = ["Overview", "Class & Section Summary", "Manual entry"]
    if teacher:
        pages = ["Academics"]
    if brand["enable_ai_assistant"] == "1":
        pages.append("AI assistant")
    if user_role in {"principal", "developer"}:
        pages.append("Audit Log")
    if developer:
        pages.append("Developer Console")
    if st.session_state.get("active_page") not in pages:
        st.session_state.active_page = "Overview"
except Exception as error:
    logger.log_event("ERROR", "app", "Could not open the configured register.", error_obj=error,
                     context=f"tenant={tenant}")
    st.error("Cannot open the configured register. Check access, credentials, headers and fee values, then reload.")
    st.stop()
school_name = brand["school_name"]
logo = ('<img width="52" height="52" style="object-fit:contain" alt="School logo" src="' +
        escape(brand["logo_url"], quote=True) + '">') if brand["logo_url"] else (
        '<svg width="52" height="52" viewBox="0 0 64 64" aria-label="School crest">'
        '<path fill="#D4AF37" d="M32 2 58 12v18q0 19-26 32Q6 49 6 30V12z"/>'
        '<path fill="#1B365D" d="m12 24 20-10 20 10-20 10zM20 32l12 6 12-6v9l-12 6-12-6z"/></svg>')
dark, light, accent = THEMES[brand["theme_preset"]]
st.html(f"""<style>
.school-banner {{background:linear-gradient(110deg,{dark},{light});border-radius:18px;color:white;
padding:1.2rem;display:flex;gap:1rem;align-items:center;flex-wrap:wrap}}
.school-banner b {{font-size:1.45rem}} .year-pill {{margin-left:auto;background:{accent};color:#151515;
border-radius:24px;padding:.3rem .8rem}}
[data-testid=stMetric] {{border-left:4px solid #4772ab;background:#edf3fa;color:#16283a !important;padding:.7rem;border-radius:8px}}
[data-testid=stMetric] [data-testid=stMetricLabel], [data-testid=stMetric] [data-testid=stMetricLabel] *, [data-testid=stMetric] [data-testid=stMetricValue], [data-testid=stMetric] [data-testid=stMetricValue] *, [data-testid=stMetric] [data-testid=stMetricDelta], [data-testid=stMetric] [data-testid=stMetricDelta] * {{color:#16283a !important}}
[data-testid=stColumn]:nth-child(2) [data-testid=stMetric] {{border-color:#318365;background:#edf7f2}}
[data-testid=stColumn]:nth-child(3) [data-testid=stMetric] {{border-color:#c58832;background:#fff6e8}}
</style><header class="school-banner">{logo}<div><b>{escape(school_name)}</b><br>
{escape(brand["school_subtitle"])}</div><span class="year-pill">Academic Year {escape(brand["academic_year"])}</span></header>""")
st.markdown(MOBILE_CSS, unsafe_allow_html=True)
st.title("School fee register")
page = st.radio(
    "Navigate", pages,
    horizontal=True, key="active_page", label_visibility="collapsed",
)
try:
    if page == "Overview":
        students, collections = register.overview(date.today().isoformat())
    else:
        students = register.students()
except Exception as error:
    logger.log_event("ERROR", "app", "Could not read the student register.", error_obj=error,
                     context=f"tenant={tenant}; page={page}")
    st.error("Cannot read the student register. Check access, headers and fee values, then reload.")
    st.stop()
st.sidebar.caption(f"Connected · {register.adapter.label} · {tenant}")
if any(not r["section"] or not r["parent"] or not r["phone"] for r in students):
    st.info("Complete migrated profiles under Manual entry > Edit student. Historical receipts without a term are allocated to Term 1.")
if warning:
    st.warning(warning)
if "notice" in st.session_state:
    st.success(st.session_state.pop("notice"))


def commit(action):
    try:
        message = action()
    except ValueError as error:
        st.error(str(error))
        return False
    except Exception as error:
        logger.log_event("ERROR", "app", "Could not save a register change.", error_obj=error,
                         context=f"tenant={tenant}")
        st.error("Could not verify the save. Reload and check the register before retrying with the same reference.")
        return False
    st.session_state.notice = message or "Student register updated."
    return True


def display_rows(rows):
    return [dict(zip(FIELDS,[r[k] for k in KEYS])) for r in rows]


def rupees(value):
    return f"₹{money(value):,.2f}"


RECEIPT_TEXT = """\U0001F3EB *{0}*
\u2705 *Fee Payment Receipt*

Dear *{1}*,
We have received the fee payment for your ward. Here are the transaction details:

- *Student:* {2} (Class {3} - {4})
- *Term:* {5}
- *Amount Paid:* *\u20B9{6}*
- *Payment Mode:* {7}
- *Date:* {8}
- *Receipt No:* `{9}`

*Remaining Balance:* *\u20B9{10}*

Thank you for your timely payment!"""

REMINDER_TEXT = """\U0001F3EB *{0}*
\U0001F514 *Friendly Fee Reminder*

Dear *{1}*,
This is a gentle reminder regarding the pending school fee for your ward:

- *Student:* {2} (Class {3} - {4})
- *Fee Paid:* \u20B9{5}
- *Balance Due:* *\u20B9{6}*

Please arrange to clear the balance at your earliest convenience. Contact the fee office if you have any questions.

Thank you!"""


def cloud_config():
    # Each additional school supplies its own sending number and access token.
    source = settings
    if settings.get("TENANT_ID"):
        tenants = base.get("tenants") or json.loads(base.get("TENANTS_JSON") or "{}")
        source = tenants.get(tenant, {})
    return {k: str(source.get("WHATSAPP_" + k) or "") for k in (
        "ACCESS_TOKEN", "PHONE_NUMBER_ID", "GRAPH_VERSION", "RECEIPT_TEMPLATE",
        "REMINDER_TEMPLATE", "LANGUAGE")}


def cloud_ready(cfg, kind):
    return (brand["whatsapp_delivery"] == "Auto" and cfg["ACCESS_TOKEN"]
            and re.fullmatch(r"[0-9]+", cfg["PHONE_NUMBER_ID"])
            and re.fullmatch(r"v[0-9]+\.[0-9]+", cfg["GRAPH_VERSION"])
            and re.fullmatch(r"[a-z0-9_]+", cfg[kind + "_TEMPLATE"]))


def whatsapp_link(phone, message):
    encoded = quote(message, safe="", encoding="utf-8")
    return f"https://api.whatsapp.com/send?phone=91{phone}&text={encoded}"


def whatsapp_button(label, phone, message, kind=None, params=()):
    if brand["enable_whatsapp"] != "1":
        return
    if re.fullmatch(r"[0-9]{10}", phone):
        link = whatsapp_link(phone, message)
        cfg = cloud_config()
        if not kind or not cloud_ready(cfg, kind):
            st.link_button(label, link)
            return
        if st.button(label):
            payload = {"messaging_product":"whatsapp", "to":"91"+phone, "type":"template",
                       "template":{"name":cfg[kind+"_TEMPLATE"], "language":{"code":cfg["LANGUAGE"] or "en"},
                                   "components":[{"type":"body", "parameters":[
                                       {"type":"text","text":str(value)} for value in params]}]}}
            try:
                response = requests.post(
                    f"https://graph.facebook.com/{cfg['GRAPH_VERSION']}/{cfg['PHONE_NUMBER_ID']}/messages",
                    headers={"Authorization":"Bearer " + cfg["ACCESS_TOKEN"]},
                    json=payload, timeout=12, allow_redirects=False)
                if response.ok and response.json()["messages"][0]["id"]:
                    st.success("Meta accepted the message.")
                else:
                    st.error(f"Cloud API returned HTTP {response.status_code}. Check the sending account and approved template.")
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as error:
                logger.log_event("ERROR", "app", "WhatsApp Cloud API delivery status is unknown.",
                                 error_obj=error, context=f"tenant={tenant}; kind={kind}")
                st.warning("Delivery status is unknown. Check WhatsApp Manager before sending again.")
        st.link_button("Open WhatsApp manually", link)
    else:
        st.caption("Add a 10-digit parent phone number under Manual entry to enable WhatsApp.")


def show_receipt(r):
    details = [
        ("Receipt No", r["receipt_no"]), ("Date", r["date"]),
        ("Student", f"{r['student_name']} ({r['student_id']})"),
        ("Class / Section", f"{r['class']} / {r['section']}"), ("Parent", r["parent"]),
        ("Term", r["term"]), ("Payment mode", r["mode"]), ("Amount paid", rupees(r["amount"])),
        ("Total fee", rupees(r["total_fee"])), ("Paid to date", rupees(r["paid"])),
        ("Remaining balance", rupees(r["balance"])), ("Received by", r["staff"]),
    ]
    lines = "".join(f"<dt>{label}</dt><dd>{escape(str(value))}</dd>" for label, value in details)
    card = f"""<style>
    .fee-receipt {{box-sizing:border-box;max-width:36rem;margin:0 auto;padding:1.25em;
        background:white;color:#172e28;border:1px solid #abc3b8;font:1rem/1.45 sans-serif}}
    .fee-receipt h2 {{font-size:1.35em;margin:0}}
    .fee-receipt dl {{display:grid;grid-template-columns:1fr 1.4fr;gap:.35em .8em}}
    .fee-receipt dd {{margin:0;text-align:right;overflow-wrap:anywhere}}
    .fee-receipt footer {{margin-top:2.5em;border-top:1px solid;padding-top:.4em}}
    @media print {{body {{margin:0}} .fee-receipt {{border:0;padding:0;font-size:10pt;break-inside:avoid}}
        .print-action {{display:none}} }}
    </style><article class="fee-receipt">{logo}<h2>{escape(school_name)}</h2><p>{escape(brand["school_address"])} · {escape(brand["school_phone"])}</p>
    <strong>Fee payment receipt</strong><dl>{lines}</dl><footer>Digitally Verified — Authorized Signatory</footer></article>"""
    if r.get("reconstructed"):
        card = card.replace("</footer>", "</footer><small>Historical copy. Profile and fee totals reconstructed from the available ledger.</small>")
    st.html(card)
    document = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>Fee receipt</title></head><body>' + card +
                '<button class="print-action" onclick="window.print()">Print Receipt</button></body></html>')
    st.download_button("Print Receipt", document.encode("utf-8"),
                       file_name="receipt-" + r["receipt_no"].replace("/", "-") + ".html",
                       mime="text/html", help="Open the downloaded receipt and select Print Receipt.")
    params = (school_name, r["parent"] or "Parent", r["student_name"], r["class"], r["section"] or "—",
              r["term"], f"{money(r['amount']):,.2f}", r["mode"],
              date.fromisoformat(r["date"]).strftime("%d-%b-%Y"), r["receipt_no"], f"{money(r['balance']):,.2f}")
    whatsapp_button("Send Receipt on WhatsApp", r["phone"], RECEIPT_TEXT.format(*params), "RECEIPT", params)
    if st.button("Close Receipt"):
        del st.session_state.last_receipt
        st.rerun()


def payment_form(student_id, key, amount=None, proposed_term=None):
    ref_key = "reference-" + key
    if st.button("New receipt reference", key="new-ref-" + key):
        st.session_state.pop(ref_key, None)
    with st.form(key, clear_on_submit=False):
        value = st.number_input("Amount (₹)", min_value=0.01, value=float(amount or 1),
                                step=1.0, disabled=amount is not None)
        term = st.selectbox("Payment term", [1,2], index=(proposed_term or 1)-1, disabled=bool(proposed_term), format_func=lambda n:f"Term {n}")
        if ref_key not in st.session_state:
            st.session_state[ref_key] = brand["receipt_prefix"] + "-" + uuid.uuid4().hex[:12].upper()
        ref = st.text_input("Receipt / bank reference", key=ref_key)
        mode = st.selectbox("Payment mode", PAYMENT_MODES)
        day = st.date_input("Payment date", value=date.today(), max_value=date.today())
        submit = st.form_submit_button("Confirm payment", type="primary")
    receipt = {}
    if submit and commit(lambda: register.payment(student_id, amount or str(value), ref,
                                                  st.session_state.username, day.isoformat(), proposed_term or term,
                                                  mode, receipt_out=receipt)):
        if receipt:
            st.session_state.last_receipt = receipt
        elif st.session_state.get("last_receipt", {}).get("receipt_no") != ref.strip().upper():
            st.session_state.pop("last_receipt", None)
        if key.startswith("proposal"):
            st.session_state.pop("proposal", None)
            st.session_state.history.append(("assistant", f"{st.session_state.notice} {student_id}, ₹{amount}."))
        st.rerun()


AUDIT_COLUMNS = {"date":"Date","receipt_no":"Receipt Ref","student_id":"Student ID",
                 "student_name":"Student Name","class":"Class","amount":"Amount","term":"Term",
                 "mode":"Payment Mode","staff":"Recorded By Staff"}


def audit_frame(events):
    return pd.DataFrame(events, columns=list(AUDIT_COLUMNS)).rename(columns=AUDIT_COLUMNS)


def student_profile(row):
    with st.container(border=True):
        st.subheader(row["name"])
        st.text(f"{row['student_id']} · Class {row['grade']} / {row['section']} · Roll {row['roll']}")
        st.text(f"{row['parent']} · {row['phone']}")
        for col, field, label in zip(st.columns(3), ("total_fee","paid","balance"), ("Annual fee","Paid","Balance")):
            col.metric(label, rupees(row[field]))
        events = register.transactions(row["student_id"])
        st.write("Payment history")
        if events:
            st.dataframe(audit_frame(events), hide_index=True)
            event = st.selectbox("Past receipt", range(len(events)),
                                 format_func=lambda n: events[n]["date"] + " · " + events[n]["receipt_no"])
            if st.button("Open receipt for print or sharing"):
                st.session_state.last_receipt = events[event]
                st.rerun()
        else:
            st.caption("No itemized receipts. Opening payments are included in the paid total.")


if page == "Overview":
    col1, section_col, col2, col3 = st.columns([1,1,1,2])
    grade = col1.selectbox("Class", ["All classes"] + list(range(1, 11)))
    sections = sorted({r["section"] for r in students if r["section"] and (grade=="All classes" or r["grade"]==str(grade))})
    section_filter = section_col.selectbox("Section", ["All"]+sections, key=f"section-{grade}")
    status = col2.selectbox("Payment status", ["All accounts","Pending","Paid","Partial","Unpaid"])
    query = col3.text_input("Find student", placeholder="Name, student ID, parent or phone").strip().casefold()
    rows = [r for r in students if (grade == "All classes" or r["grade"] == str(grade))
            and (section_filter=="All" or section_filter==r["section"])
            and (status=="All accounts" or status==r["status"] or (status=="Pending" and money(r["balance"])>0))
            and any(query in r[key].casefold() for key in ("name", "student_id", "parent", "phone"))]
    if query and len(rows) > 1 and rows[0]["phone"].strip() and all(
        row["phone"] == rows[0]["phone"] for row in rows
    ):
        parents = ", ".join(dict.fromkeys(row["parent"].strip() for row in rows if row["parent"].strip()))
        paid = sum(money(row["paid"]) for row in rows)
        balance = sum(money(row["balance"]) for row in rows)
        st.info(
            f"**Family fee summary** · Parent {parents or 'Unknown'} · Phone {rows[0]['phone']} · "
            f"{len(rows)} children found · Total paid ₹{paid:,.2f} · Outstanding ₹{balance:,.2f}"
        )
    cols = st.columns(3)
    cols[0].metric("Students", len(rows))
    for col, key, label in zip(cols[1:], ["paid", "balance"], ["Collected", "Outstanding"]):
        value = sum(money(r[key]) for r in rows)
        col.metric(label, f"₹{value:,.2f}".removesuffix(".00"))
    annual = sum(money(r["total_fee"]) for r in students)
    fraction = float(sum(money(r["paid"]) for r in students)/annual) if annual else 0.0
    st.progress(fraction, text=f"Annual fee collection · {fraction:.1%} across active accounts")
    st.subheader("Today's collection")
    st.caption("Payments dated today across all active accounts.")
    total_col, cash_col, bank_col = st.columns(3)
    total_col.metric("Today's Total", f"₹{sum(collections.values()):,.2f}")
    cash_col.metric("Cash", f"₹{collections['Cash']:,.2f}")
    bank_col.metric("UPI / Bank", f"₹{collections['UPI'] + collections['Bank Transfer']:,.2f}")
    st.subheader("Student accounts")
    if rows:
        view = display_rows(rows)
        for item in view:
            item["Status"] = {"Paid":"🟢 Paid","Partial":"🟡 Partial","Unpaid":"🔴 Unpaid"}[item["Status"]]
        st.dataframe(view, hide_index=True, use_container_width=True)
    else:
        st.info("No students match these filters.")


    if rows:
        for col, fmt in zip(st.columns(2), ["csv","xlsx"]):
            col.download_button("Download " + fmt.upper(), export_register(rows,fmt), "fee-register."+fmt)

    reminder_rows = rows
    scope = "Current filters"
    if brand["enable_whatsapp"] == "1":
        st.subheader("Pending Fee Reminder Center")
        scope = st.radio("Reminder scope", ["Current filters", "Class-wise", "Whole school"], horizontal=True)
        if scope == "Class-wise":
            reminder_class = st.selectbox("Reminder class", range(1,11))
            reminder_rows = [r for r in students if r["grade"] == str(reminder_class)]
        elif scope == "Whole school":
            reminder_rows = students
    pending = {r["student_id"]: r for r in reminder_rows if money(r["balance"]) > 0}
    if brand["enable_whatsapp"] == "1" and not pending:
        st.caption("No pending accounts in this selection.")
    if pending and brand["enable_whatsapp"] == "1":
        due = sum(money(r["balance"]) for r in pending.values())
        st.caption(f"{len(pending)} pending accounts · ₹{due:,.2f} outstanding")
        recipient = st.selectbox("Pending student", list(pending),
                                 format_func=lambda sid: f"{pending[sid]['name']} · {sid}")
        child = pending[recipient]
        reminder_links = []
        for sid, row in pending.items():
            params = (school_name, row["parent"] or "Parent", row["name"], row["grade"],
                      row["section"] or "—", f"{money(row['paid']):,.2f}", f"{money(row['balance']):,.2f}")
            message = REMINDER_TEXT.format(*params)
            if sid == recipient:
                whatsapp_button("Send WhatsApp Reminder", row["phone"], message, "REMINDER", params)
            link = whatsapp_link(row["phone"], message) if re.fullmatch(r"[0-9]{10}", row["phone"]) else ""
            reminder_links.append({"Student ID": sid, "Reminder": message, "WhatsApp link": link})
        st.download_button("Download reminder CSV", pd.DataFrame(reminder_links).to_csv(index=False).encode("utf-8-sig"),
                           "pending-fee-reminders.csv", "text/csv")
        if scope == "Current filters" and len(rows) > 1 and query and query in child["phone"] and all(r["phone"] == child["phone"] for r in rows):
            names = ", ".join(r["name"] for r in rows)
            due = sum(money(r["balance"]) for r in rows)
            message = (f"Dear Parent, a friendly fee reminder from {school_name} for {names}. "
                       f"Combined balance due: ₹{due:,.2f}. Please contact the fee office "
                       "if you have any questions. Thank you.")
            whatsapp_button("Send Combined Family Reminder on WhatsApp", child["phone"], message)

elif page == "Class & Section Summary":
    st.subheader("Class & Section Summary")
    if students:
        frame = pd.DataFrame(students)
        frame["grade"] = frame["grade"].astype(int)
        for k in ("paid","balance"):
            frame[k] = frame[k].map(money)
        frame["section"] = frame["section"].replace("", "Unassigned")
        totals = frame.groupby(["grade","section"]).agg(
            Students=("student_id","count"), Collected=("paid","sum"), Outstanding=("balance","sum")).reset_index()
        if user_role in {"principal", "developer"}:
            by_class = totals.groupby("grade")[["Collected","Outstanding"]].sum().astype(float)
            st.subheader("Annual fees by class")
            for grade_val, row_vals in by_class.iterrows():
                collected_amt = float(row_vals["Collected"])
                outstanding_amt = float(row_vals["Outstanding"])
                total_amt = collected_amt + outstanding_amt
                ratio = (collected_amt / total_amt) if total_amt > 0 else 0.0
                st.progress(ratio, text=f"Class {grade_val} · Collected ₹{collected_amt:,.0f} · Outstanding ₹{outstanding_amt:,.0f} ({ratio:.1%})")
            modes = dict.fromkeys(PAYMENT_MODES, 0)
            for event in register.transactions(current_year=True):
                modes[event["mode"]] += money(event["amount"])
            st.subheader("Register payments by mode")
            st.caption("Itemized payments in the current register, including archived accounts. Opening balances are excluded.")
            total_modes = float(sum(modes.values()))
            for mode_name, mode_amt in modes.items():
                amt_float = float(mode_amt)
                mode_ratio = (amt_float / total_modes) if total_modes > 0 else 0.0
                st.progress(mode_ratio, text=f"{mode_name} · ₹{amt_float:,.2f} ({mode_ratio:.1%})")
        st.dataframe(totals.rename(columns={"grade":"Class","section":"Section"}),hide_index=True)
    else:
        st.info("No active students.")

elif page == "Manual entry":
    if receipt := st.session_state.get("last_receipt"):
        show_receipt(receipt)
    actions = ["Record payment", "Add student", "Edit student", "Archive student", "Archived accounts"]
    if principal:
        actions.append("Delete student")
    action = st.radio("Action", actions, horizontal=True)
    selected = None
    if action in ("Record payment", "Edit student", "Archive student"):
        class_col, section_col = st.columns(2)
        grade = class_col.selectbox("Filter by Class", ["All classes", *range(1, 11)])
        class_rows = [row for row in students if grade == "All classes" or row["grade"] == str(grade)]
        sections = sorted({row["section"] for row in class_rows if row["section"]})
        section = section_col.selectbox("Filter by Section", ["All", *sections], key=f"manual-section-{grade}")
        by_id = {row["student_id"]: row for row in class_rows if section == "All" or row["section"] == section}
        sid = st.selectbox("Student account", by_id.keys(),
                           format_func=lambda k: f"{by_id[k]['name']} · {k} · Class {by_id[k]['grade']}")
        selected = by_id.get(sid)
    if selected:
        student_profile(selected)
    if action == "Delete student" and principal:
        accounts = students + register.archived_students()
        if accounts:
            names = {r["student_id"]: r["name"] for r in accounts}
            sid = st.selectbox("Account to permanently delete", list(names), index=None,
                               format_func=lambda k: f"{k} · {names[k]}")
            if sid:
                st.warning(f"Deleting {sid} permanently removes the student and all payment history.")
                confirm = st.text_input("Type the Student ID to confirm", key="delete-confirm-" + sid)
                if st.button("Permanently delete student", disabled=confirm != sid):
                    if confirm == sid and commit(lambda: register.delete_student(sid)):
                        st.rerun()
        else:
            st.info("No student accounts to delete.")
    elif action == "Archived accounts":
        try:
            archived = register.archived_students()
        except Exception as error:
            logger.log_event("ERROR", "app", "Could not load archived student accounts.", error_obj=error,
                             context=f"tenant={tenant}")
            st.error("Could not load archived accounts. Check the configured register and reload.")
        else:
            if archived:
                st.dataframe(display_rows(archived), hide_index=True, use_container_width=True)
                archived_by_id = {row["student_id"]: row for row in archived}
                archived_id = st.selectbox(
                    "Archived student account", archived_by_id,
                    format_func=lambda sid: f"{archived_by_id[sid]['name']} · {sid}",
                )
                student_profile(archived_by_id[archived_id])
                if st.button("Restore account") and commit(lambda: register.unarchive(archived_id)):
                    st.rerun()
            else:
                st.info("No archived accounts.")
    elif action == "Add student" or (action == "Edit student" and selected):
        row = selected or {}
        if not row:
            new_grade = st.selectbox("Admission class", range(1,11))
            default_fee = json.loads(brand["class_fees_json"])[str(new_grade)]
        with st.form("profile-" + row.get("student_id", "new")):
            sid_input = st.text_input("Student ID", row.get("student_id", ""), disabled=bool(row))
            name = st.text_input("Student name", row.get("name", ""))
            section = st.text_input("Section",row.get("section",""))
            parent = st.text_input("Parent Name",row.get("parent",""))
            phone = st.text_input("Phone Number (10 digits)",row.get("phone",""),max_chars=10)
            remarks = st.text_area("Remarks (optional)",row.get("remarks",""))
            a, b, c = st.columns(3)
            contact_only = bool(row) and not principal
            grade_input = a.number_input("Class", 1, 10, int(row["grade"]), disabled=contact_only) if row else new_grade
            roll = b.number_input("Roll number", 1, 9999, int(row.get("roll", 1)), disabled=contact_only)
            fee = c.number_input("Total fee (₹)", min_value=0.0, value=float(row["total_fee"] if row else default_fee), disabled=contact_only, key=f"profile-fee-{sid_input}-{grade_input}")
            if st.form_submit_button("Save student", type="primary"):
                if commit(lambda: register.save_student(sid_input, name, grade_input, roll, fee, section=section,parent=parent,phone=phone,remarks=remarks,create=not row)):
                    st.rerun()
    elif selected:
        st.write(f"Outstanding balance · ₹{selected['balance']}")
        if action == "Record payment":
            if money(selected["balance"]):
                payment_form(sid, "manual-" + sid)
            else:
                st.success("Account settled.")
        if action == "Archive student":
            agreed = st.checkbox("Remove this settled account from active lists", key="archive-" + sid)
            if st.button("Archive account", disabled=not agreed) and commit(lambda: register.archive(sid)):
                st.rerun()
    else:
        st.info("No students match these filters." if students else "Add a student to begin.")


elif page == "AI assistant":
    st.subheader("Fee assistant")
    provider = settings.get("LLM_PROVIDER", "openai").lower()
    api_key = {"openai": "OPENAI_API_KEY", "gemini": "GOOGLE_API_KEY"}.get(provider)
    if not api_key or not settings.get(api_key):
        st.info("Configure an OpenAI or Gemini API key to enable chat. Manual entry is available.")
    else:
        st.caption(f"Chat sends your question and matching register data to {provider}.")
        history = st.session_state.setdefault("history", [])
        for role, body in history:
            st.chat_message(role).write(body)
        if download := st.session_state.get("chat_download"):
            st.download_button("Download register",download[1],download[0])
        if proposal := st.session_state.get("proposal"):
            st.write(f"**{proposal['name']} · {proposal['student_id']} · ₹{proposal['amount']}**")
            payment_form(proposal["student_id"], "proposal-" + proposal["student_id"] + str(proposal["term"]) + proposal["amount"], proposal["amount"],proposal["term"])
            if st.button("Discard proposal"):
                del st.session_state.proposal
                history.append(("assistant", "Payment proposal discarded."))
                st.rerun()
        elif prompt := st.chat_input("Ask about a student, class balance or payment"):
            history.append(("user", prompt))
            try:
                from agent import answer
                with st.spinner("Checking the register…"):
                    downloads = []
                    body, proposals = answer(settings, register, history, downloads)
                    if downloads:
                        st.session_state.chat_download = downloads[-1]
                if proposals:
                    st.session_state.proposal = proposals[0]
            except Exception as error:
                logger.log_event("ERROR", "app", "AI assistant request failed.", error_obj=error,
                                 context=f"tenant={tenant}; provider={provider}")
                body = "The assistant could not complete this request. Check the provider settings or try manual entry."
            history.append(("assistant", body))
            st.rerun()

elif page == "Audit Log" and user_role in {"principal", "developer"}:
    st.subheader("Payment audit log")
    events = register.transactions()
    search = st.text_input("Search transactions", placeholder="Receipt, student, date or staff").strip().casefold()
    a,b = st.columns(2)
    mode = a.selectbox("Filter by payment mode", ["All", *PAYMENT_MODES])
    staff = b.selectbox("Recorded by", ["All", *sorted({p["staff"] for p in events})])
    matches = [p for p in events if (mode == "All" or p["mode"] == mode)
               and (staff == "All" or p["staff"] == staff)
               and any(search in str(p[k]).casefold() for k in AUDIT_COLUMNS)]
    frame = audit_frame(matches)
    st.dataframe(frame, hide_index=True)
    safe = frame.map(lambda v: "'" + v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v)
    st.download_button("Download audit CSV", safe.to_csv(index=False).encode("utf-8-sig"), "payment-audit.csv")

elif page == "Developer Console" and developer:
    st.subheader("Developer Console")
    with st.expander("School branding and features"):
        with st.form("branding"):
            changes = {}
            for k in ("school_name","school_subtitle","school_address","school_phone","logo_url","academic_year","receipt_prefix"):
                changes[k] = st.text_input(k.replace("_"," ").title(), brand[k])
            changes["theme_preset"] = st.selectbox("Theme", list(THEMES), index=list(THEMES).index(brand["theme_preset"]))
            for k,label in (("enable_ai_assistant","AI Assistant"),("enable_whatsapp","WhatsApp reminders and receipts")):
                changes[k] = "1" if st.toggle(label,brand[k]=="1") else "0"
            if st.form_submit_button("Save branding") and commit(lambda:register.update_settings(changes)):
                st.rerun()

    with st.expander("Official WhatsApp Cloud API"):
        cfg = cloud_config()
        st.caption("Set WHATSAPP_ACCESS_TOKEN, WHATSAPP_PHONE_NUMBER_ID and WHATSAPP_GRAPH_VERSION "
                   "in this school's secrets. Set WHATSAPP_RECEIPT_TEMPLATE and WHATSAPP_REMINDER_TEMPLATE "
                   "to approved positional body templates. WHATSAPP_LANGUAGE defaults to en.")
        for kind, template in (("RECEIPT", RECEIPT_TEXT), ("REMINDER", REMINDER_TEXT)):
            st.write(kind.title() + (" · Cloud API configured" if cloud_ready(cfg, kind) else " · WhatsApp link"))
            st.code(re.sub(r"\{(\d+)\}", lambda m: "{{" + str(int(m[1])+1) + "}}", template), language=None)
        delivery = st.selectbox("WhatsApp delivery", ["Auto", "Links only"],
                                index=int(brand["whatsapp_delivery"] == "Links only"))
        if st.button("Save WhatsApp delivery") and commit(lambda:register.update_settings({"whatsapp_delivery":delivery})):
            st.rerun()

    with st.expander("Class-wise default fees"):
        with st.form("fees"):
            fees = json.loads(brand["class_fees_json"])
            cols = st.columns(2)
            for i in range(1,11):
                fees[str(i)] = cols[(i-1)%2].number_input(f"Class {i} annual fee",min_value=0.01,
                                                          value=float(fees[str(i)]),step=100.0)
            if st.form_submit_button("Save fee structure") and commit(
                    lambda:register.update_settings({"class_fees_json":json.dumps(fees)})):
                st.rerun()

    with st.expander("Bulk student import"):
        st.caption("Required columns: " + ", ".join(IMPORT_FIELDS))
        upload = st.file_uploader("Student profiles", type=["csv","xlsx"])
        if upload and st.button("Validate and import"):
            def import_upload():
                reader = pd.read_csv if upload.name.lower().endswith(".csv") else pd.read_excel
                try:
                    table = reader(upload,dtype=str,keep_default_na=False)
                except Exception as error:
                    raise ValueError("Could not read the uploaded spreadsheet.") from error
                missing = set(IMPORT_FIELDS) - set(table.columns)
                if missing:
                    raise ValueError("Missing columns: " + ", ".join(sorted(missing)))
                return register.import_students(table.to_dict("records"))
            if commit(import_upload):
                st.rerun()

    with st.expander("Academic year rollover"):
        if st.button("Prepare full school backup"):
            st.session_state.school_backup = register.backup()
        backup = st.session_state.get("school_backup")
        if backup:
            st.download_button("Download full backup",backup,f"{tenant}-school-backup.json","application/json")
        target = st.text_input("Next academic year", placeholder="2027–28")
        carry = st.checkbox("Add outstanding balances to the next class fee", value=True)
        st.caption("Class 10 is archived. Classes 1–9 advance and start a new fee ledger at the next class rate.")
        confirm = st.text_input("After downloading the backup, type the new academic year to confirm")
        if st.button("Roll over school year",disabled=not backup or not target or confirm!=target):
            if commit(lambda:register.rollover(target,carry,hashlib.sha256(backup).hexdigest())):
                st.session_state.pop("school_backup",None)
                st.session_state.pop("last_receipt",None)
                st.rerun()

    with st.expander("Demo data controls"):
        if st.button("Load sample records into empty school") and commit(lambda:register.demo_control("load")):
            st.rerun()
        st.warning("Clear removes all student rows and historical receipts for this school.")
        confirm_clear = st.text_input(f"Prepare a backup above, then type CLEAR {tenant}")
        if st.button("Clear all student records",disabled=not backup or confirm_clear != f"CLEAR {tenant}"):
            if commit(lambda:register.demo_control("clear",hashlib.sha256(backup).hexdigest())):
                for k in ("school_backup","proposal","history","chat_download","last_receipt"):
                    st.session_state.pop(k,None)
                st.rerun()
