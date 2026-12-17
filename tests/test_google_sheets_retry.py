"""Focused tests for Google Sheets quota retry behavior."""
from types import SimpleNamespace

import pytest

import database


class QuotaAPIError(Exception):
    def __init__(self):
        self.response = SimpleNamespace(status_code=429)


def test_retry_google_read_uses_exponential_backoff_for_quota_errors(monkeypatch):
    attempts = []
    delays = []

    monkeypatch.setattr(database, "_is_google_quota_error", lambda error: isinstance(error, QuotaAPIError))
    monkeypatch.setattr(database.time, "sleep", delays.append)

    def operation():
        attempts.append(None)
        if len(attempts) < 4:
            raise QuotaAPIError()
        return "ok"

    assert database.retry_google_read(operation) == "ok"
    assert len(attempts) == 4
    assert delays == [1, 2, 4]


def test_retry_google_read_does_not_retry_non_quota_errors(monkeypatch):
    monkeypatch.setattr(database, "_is_google_quota_error", lambda error: False)
    monkeypatch.setattr(database.time, "sleep", lambda _: pytest.fail("sleep should not be called"))

    with pytest.raises(ValueError, match="unexpected"):
        database.retry_google_read(lambda: (_ for _ in ()).throw(ValueError("unexpected")))


def test_google_sheets_read_cache_is_available():
    assert hasattr(database._google_client, "clear")
    assert hasattr(database._cached_google_worksheet_values, "clear")


def test_google_sheet_save_clears_cached_reads_after_a_successful_write(monkeypatch):
    calls = []

    class Book:
        def values_batch_update(self, payload):
            calls.append(("write", payload))

    adapter = object.__new__(database.GoogleSheet)
    adapter.book = Book()
    monkeypatch.setattr(database, "clear_google_sheet_read_cache", lambda: calls.append(("clear", None)))

    adapter.save([], 0)

    assert [call[0] for call in calls] == ["write", "clear"]