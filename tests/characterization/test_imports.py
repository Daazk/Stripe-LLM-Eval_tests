"""Каждый модуль приложения импортируется сам по себе (ловит битые пути и циклы после перестановок)."""

import importlib
import pkgutil

import pytest

import app


def all_modules():
    return sorted(m.name for m in pkgutil.walk_packages(app.__path__, "app.") if not m.name.endswith("__main__"))


@pytest.mark.parametrize("name", all_modules())
def test_module_imports_cleanly(name):
    importlib.import_module(name)
