import json
import os
import re
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent


def login_accounts(settings):
    accounts = {}
    for role, prefix in (("admin", "ADMIN"), ("teacher", "TEACHER"), ("principal", "PRINCIPAL"), ("developer", "DEV")):
        username = settings.get(f"{prefix}_USERNAME")
        password = settings.get(f"{prefix}_PASSWORD")
        if isinstance(username, str) and username and isinstance(password, str) and password:
            accounts[role] = (username, password)
    teacher_accounts = settings.get("teacher_accounts")
    if isinstance(teacher_accounts, dict):
        for username, password in teacher_accounts.items():
            if isinstance(username, str) and username and isinstance(password, str) and password and "teacher" not in accounts:
                accounts["teacher"] = (username, password)
                break
    return accounts


def load_config(secrets=None):
    """Precedence: Cloud secrets, process environment, local .env."""
    return {**dotenv_values(ROOT / ".env"), **os.environ, **dict(secrets or {})}



def tenant_configs(base):
    """Single-school settings keep their original credentials and storage path."""
    tenants = base.get("tenants") or json.loads(base.get("TENANTS_JSON") or "{}")
    if not tenants:
        return {"default": base}
    # Existing single-school deployments can add tenants without moving their data.
    legacy = any(base.get(key) for key in ("ADMIN_USERNAME","PRINCIPAL_USERNAME","SHEET_ID"))
    result = {"default":base} if legacy else {}
    sheets = {base["SHEET_ID"]} if legacy and base.get("SHEET_ID") else set()
    for slug, overrides in tenants.items():
        if slug in result:
            raise ValueError("The default school ID is already configured.")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", slug):
            raise ValueError("Use lowercase school IDs containing letters, numbers, hyphens or underscores.")
        # School credentials and database identifiers must be configured independently.
        common = {k: v for k, v in base.items() if not k.startswith(("ADMIN_", "PRINCIPAL_"))
                  and k not in ("SHEET_ID", "tenants", "TENANTS_JSON", "SCHOOL_NAME")}
        cfg = {**common, **overrides, "TENANT_ID": slug}
        if cfg.get("MODE", "LOCAL").upper() == "GSHEETS":
            sheet = cfg.get("SHEET_ID")
            if not sheet or sheet in sheets:
                raise ValueError("Each Google Sheets school needs a distinct SHEET_ID.")
            sheets.add(sheet)
        result[slug] = cfg
    return result
