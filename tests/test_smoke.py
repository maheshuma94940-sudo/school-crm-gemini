"""Basic import coverage for core application modules."""
import importlib

import pytest


@pytest.mark.parametrize("module_name", ["config", "logger", "database"])
def test_core_module_imports_cleanly(module_name):
    importlib.import_module(module_name)