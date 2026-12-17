# PROJECT BRAIN: School Fee Management Portal

## Architecture & File Map
- `app.py`: Main Streamlit UI, role-based access, bulk messaging center, receipts.
- `database.py`: Google Sheets integration (CRUD for students, fees, school config).
- `agent.py` & `tools.py`: AI voice/chat assistant and automated fee tools.
- `config.py`: App settings, environment flags (`DEV` vs `PROD`), branding config.
- `logger.py`: Centralized error logging to Console + Google Sheets (`System_Logs`).

## Strict Engineering & Git Rules (For AI Agents)
1. **Branching Rule:** NEVER commit directly to `main` or `dev`. Always create a new branch from `dev` named `feature/<short-name>` before editing code.
2. **Error Handling Rule:** Wrap all database and external API calls in `try...except` blocks and log failures using `logger.log_event("ERROR", "<module>", "<msg>", error_obj=e)`.
3. **Database Safety:** Never mix `DEV` test data with `PROD` client sheets. Check `APP_ENV` in `config.py`.
4. **Verification Rule:** After any code modification, run automated tests (`pytest`) and verify syntax before marking the task complete.
5. **Changelog:** Append a brief 1-line summary of changes with date to `CHANGELOG.md`.