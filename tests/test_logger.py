"""Tests for centralized event persistence."""
import pytest

import database
import logger


@pytest.mark.parametrize("level", ["INFO", "WARNING", "ERROR"])
def test_log_event_persists_each_event_level_to_system_logs(monkeypatch, level):
    rows = []
    monkeypatch.setattr(database, "append_system_log", lambda row: rows.append(row) or True)
    monkeypatch.setattr(logger.logging, "info", lambda message: None)
    monkeypatch.setattr(logger.logging, "error", lambda message: None)

    logger.log_event(level, "test_module", "Test message", context="test-context")

    assert len(rows) == 1
    timestamp, env, persisted_level, module, message, traceback, context = rows[0]
    assert timestamp
    assert persisted_level == level
    assert module == "test_module"
    assert message == "Test message"
    assert traceback == ""
    assert context == "test-context"


def test_log_event_persists_exception_detail_in_context(monkeypatch):
    rows = []
    monkeypatch.setattr(database, "append_system_log", lambda row: rows.append(row) or True)
    monkeypatch.setattr(logger.logging, "error", lambda message: None)

    try:
        raise RuntimeError("worksheet access denied")
    except RuntimeError as error:
        logger.log_event("ERROR", "academics", "Could not load exam marks.", error_obj=error, context="tenant=default")

    assert "RuntimeError: worksheet access denied" in rows[0][6]
    assert "RuntimeError" in rows[0][5]