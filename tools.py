from langchain_core.tools import tool

from database import FIELDS, KEYS, money


def export_register(rows, fmt):
    """Build a filtered office download, preserving identifiers as text in Excel."""
    import csv
    from io import BytesIO, StringIO
    numeric = {"total_fee","term1","term2","paid","balance"}
    values = [[float(r[k]) if k in numeric else r[k] for k in KEYS] for r in rows]
    if fmt == "csv":
        out = StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(FIELDS)
        for row in values:
            writer.writerow(["'" + v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in row])
        return out.getvalue().encode("utf-8-sig")
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "Fee register"
    sheet.append(FIELDS)
    for row in values:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value,str):
                cell.data_type = "s"
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def build_tools(register, proposals, downloads=None):
    @tool
    def search_student(query: str = "", grade: int = 0, section: str = "", roll: int = 0) -> list:
        """Find active students by exact ID or partial name. Use IDs to resolve ambiguity."""
        query = query.strip().casefold()
        if not any((query,grade,section,roll)):
            return []
        return [r for r in register.students()
                if (not grade or str(grade)==r["grade"]) and (not section or section.strip().upper()==r["section"])
                and (not roll or str(roll)==r["roll"]) and (not query or r["student_id"].casefold()==query or query in r["name"].casefold())]

    @tool
    def get_pending_by_class(grade: int, section: str = "") -> list:
        """List students with outstanding fees in a class from 1 to 10."""
        if not 1 <= grade <= 10:
            raise ValueError("Select a class from 1 to 10.")
        return [r for r in register.students() if r["grade"] == str(grade) and (not section or r["section"]==section.strip().upper()) and money(r["balance"]) > 0]

    @tool
    def update_fee_payment(student_id: str, amount: str, term: int) -> str:
        """Prepare one payment for staff review. Only a staff confirmation commits it."""
        rows = search_student.invoke({"query": student_id})
        row = next((r for r in rows if r["student_id"] == student_id.strip().upper()), None)
        value = money(amount)
        if not row or not 0 < value <= money(row["balance"]):
            raise ValueError("Check the exact student ID, amount and outstanding balance.")
        if term not in (1,2):
            raise ValueError("Specify the payment term.")
        if proposals:
            raise ValueError("Review one payment at a time.")
        proposals.append(dict(student_id=row["student_id"], name=row["name"], amount=str(value),term=term))
        return "Payment prepared. Staff must review the student and enter the receipt reference to confirm."

    @tool
    def generate_call_script(student_id: str) -> str:
        """Draft a private, polite English fee-reminder script for one exact student ID."""
        row = next((r for r in register.students() if r["student_id"] == student_id.strip().upper()), None)
        if not row:
            raise ValueError("Student ID not found.")
        brief = (f"Staff notes: Parent {row['parent'] or 'unknown'}, phone {row['phone'] or 'missing'}. "
                 f"Term 1 paid INR {row['term1']}, Term 2 paid INR {row['term2']}, "
                 f"balance INR {row['balance']}. Remarks: {row['remarks'] or 'None'}.")
        if money(row["balance"]) == 0:
            return brief + " Account settled. No reminder needed."
        return (brief + f" Hello, this is the school office. May I speak with {row['parent'] or 'the guardian'}? "
                f"[Verify guardian identity.] We have INR {row['balance']} outstanding for {row['name']}. "
                "If you have already paid, could you share your receipt reference? Thank you.")

    @tool
    def export_fee_register(fmt: str, grade: int = 0, section: str = "") -> str:
        """Prepare a downloadable CSV or XLSX, optionally restricted by class and section."""
        fmt = fmt.lower()
        if fmt not in ("csv","xlsx") or not 0 <= grade <= 10:
            raise ValueError("Select csv or xlsx and a valid class.")
        rows = [r for r in register.students() if (not grade or str(grade)==r["grade"])
                and (not section or section.strip().upper()==r["section"])]
        if downloads is None:
            return "Use the download buttons in Overview."
        downloads.append(("fee-register."+fmt, export_register(rows,fmt)))
        return f"Prepared {len(rows)} accounts for download."

    return [export_fee_register, search_student, get_pending_by_class, update_fee_payment, generate_call_script]
