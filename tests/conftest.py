"""Rend `src/`, `mock-api/` et `tests/` importables même sans installation du paquet."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for folder in ("src", "mock-api", "tests"):
    path = str(ROOT / folder)
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture(autouse=True)
def example_sharepoint_links(monkeypatch):
    # Liens fictifs (contoso) : les tests ne dépendent pas du fichier local propre au tenant.
    links = (ROOT / "knowledge" / "sharepoint-links.example.json").read_text(encoding="utf-8")
    monkeypatch.setenv("KNOWLEDGE_SHAREPOINT_URLS", links)
