import traceback
import logging
from datetime import datetime
import os
import requests

# Local console logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

def log_event(level: str, module: str, message: str, error_obj: Exception = None, context: str = ""):
    """
    Logs errors/events to Console, Google Sheets ('System_Logs' tab), and optional n8n WhatsApp webhook.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    env = os.getenv("APP_ENV", "PROD")  # 'DEV' or 'PROD'
    if error_obj:
        tb_str = "".join(traceback.format_exception(error_obj))
    else:
        active_tb = traceback.format_exc()
        tb_str = active_tb if level.upper() == "ERROR" and active_tb.strip() != "NoneType: None" else ""
    error_detail = f"{type(error_obj).__name__}: {error_obj}" if error_obj else ""
    log_context = f"{context}; Exception: {error_detail}" if context and error_detail else (error_detail or context)
    
    # 1. Print to Streamlit Cloud / Local Console
    log_msg = f"[{env}] [{module}] {message} | Context: {log_context}"
    if level.upper() == "ERROR":
        logging.error(f"{log_msg}\n{tb_str}")
    else:
        logging.info(log_msg)

    # 2. Persistent Storage in Google Sheets ('System_Logs' worksheet)
    try:
        import database  # Uses your existing Google Sheets connection
        if hasattr(database, "append_system_log"):
            database.append_system_log([timestamp, env, level.upper(), module, message, tb_str[:1000], log_context])
    except Exception as sheet_err:
        logging.warning(f"Could not write log to Google Sheets: {sheet_err}")

    # 3. Instant WhatsApp Alert via n8n for Critical PROD Errors
    n8n_webhook = os.getenv("N8N_ERROR_WEBHOOK_URL", "")
    if level.upper() == "ERROR" and env == "PROD" and n8n_webhook:
        try:
            payload = {
                "timestamp": timestamp,
                "env": env,
                "module": module,
                "error": message,
                "traceback": tb_str[:500]
            }
            requests.post(n8n_webhook, json=payload, timeout=3)
        except Exception:
            pass