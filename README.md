## Section and term upgrade

Stop Streamlit before updating. Back up the current register. Copy project files over the previous installation, keep your .env and existing data, install requirements again, then restart. A fresh folder creates the 30-student section demo. Existing accounts retain their IDs, rolls, balances, receipt references and archived status. Historical money without a term is allocated to Term 1. Complete missing sections and guardian details in Edit student. New payments require a term. No fixed term dues are assumed.

The register has 15 administrative columns. The companion students_data.ledger.csv (FeeLedger in Sheets) stores receipt details and archival flags. Back up both together while the app is stopped. Use app forms for all edits. The Summary tab groups all active accounts. Overview downloads match the selected filters. Ask the AI to export Class 1 Section A to Excel, or search by class, section and roll.

# Avenue School fee office

A staff-only Streamlit MVP for a single school. Python 3.12 is the target runtime. Prices are in INR.

## Run on Windows

Extract the project, open PowerShell in the school_fee_agent folder and run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

Set ADMIN_USERNAME and a private ADMIN_PASSWORD. Keep MODE=LOCAL for the first run.

```powershell
.\.venv\Scripts\python -m streamlit run app.py
```

On macOS/Linux use python3.12 -m venv .venv and .venv/bin/python. The first authenticated local session creates students_data.csv with 30 fictional students. Running python sample_data.py also creates it and preserves an existing file. Keep real data and credentials outside source control.

## Try the office workflow

1. Sign in, select Class 1 and Pending. Meera Rao (AV003) has ₹18,000 outstanding in the demo.
2. Record ₹500 for AV003 under Manual entry using receipt DEMO-001. The balance becomes ₹17,500. Submitting the same receipt, student, date and amount again is idempotent.
3. Configure LLM_PROVIDER=openai and OPENAI_API_KEY, or gemini and GOOGLE_API_KEY. Restart. Ask “Class 1లో ఎవరి ఫీజు pending ఉంది?” or “Prepare a ₹200 Term 2 payment for AV003.” Review the student, enter a genuine receipt reference and confirm. Discard cancels a proposal.
4. Add or edit accounts under Manual entry. Archive hides a settled account while retaining its payment history. Filters apply to all three overview totals.

## Google Sheets and Community Cloud

Create a private spreadsheet and a Google service account, enable Google Sheets API and share the spreadsheet with the service account email as Editor. Use the ID between /d/ and /edit in its URL. The app creates an empty FeeRegister tab. Local records do not automatically migrate. On a local machine use an absolute GOOGLE_APPLICATION_CREDENTIALS path or GOOGLE_SERVICE_ACCOUNT_JSON.

For Community Cloud set the entry point to school_fee_agent/app.py (or app.py if the files are at the repo root), select Python 3.12 and enter TOML in the app's Secrets settings:

```toml
MODE = "GSHEETS"
SHEET_ID = "your-spreadsheet-id"
ADMIN_USERNAME = "office"
ADMIN_PASSWORD = "replace-with-a-private-password"
LLM_PROVIDER = "openai"
OPENAI_API_KEY = "your-api-key"

[gcp_service_account]
type = "service_account"
project_id = "your-project"
private_key_id = "from-the-json"
private_key = """-----BEGIN PRIVATE KEY-----
paste the multiline key here
-----END PRIVATE KEY-----
"""
client_email = "from-the-json"
token_uri = "https://oauth2.googleapis.com/token"
```

Copy the values from your downloaded service-account JSON. Configure top-level settings before the service-account table. Cloud secrets override environment variables and .env. Staff login is required in all modes. With incomplete Sheets settings a visible banner identifies local demo mode. With configured credentials, a Sheets access or write failure stops the operation to keep live payments in one register. Cloud local files are temporary. Use GSHEETS for persistent cloud data.

## Storage and extension points

database.py owns the schema, Decimal fee rules, archive policy and receipt handling. The register and receipt ledger are saved together using local recovery journaling or one Sheets batch request. A host-local SQLite lock serializes cooperating app writers. Run one hosted app instance per sheet. Give staff view or backup access to the sheet and use the app for writes. Direct sheet edits and multiple hosts bypass the lock. Back up the complete register, including opening balances and payment history.

tools.py defines the typed LangChain tools. agent.py selects the provider and executes bounded tool calls. Chat transmits questions and tool results to the selected provider. Use fictional data for demonstrations and enable live AI only with school approval.

For receipts, use the stored student ID and payment reference. For outbound reminders, add a separate delivery service with consent and delivery tracking. For multi-school support, add school-scoped identity and authorization before sharing storage across schools. The MVP uses one configured staff identity.
