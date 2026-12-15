from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any

import pytest

from desksnap import server
from desksnap.audit import AuditLogger
from desksnap.config import Settings, load_settings
from desksnap.sessions import SessionRegistry

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_backend import FakeBackend  # noqa: E402


def _base_settings(tmp_path: Any, **overrides: Any) -> Settings:
    base = load_settings([])
    values: dict[str, Any] = {
        "settle_timeout": 0.8,
        "settle_quiet": 0.04,
        "command_timeout": 5.0,
        "audit_enabled": True,
        "audit_dir": str(tmp_path / "audit"),
        "artifact_dir": str(tmp_path / "artifacts"),
    }
    values.update(overrides)
    return dataclasses.replace(base, **values)


@pytest.fixture
def fake() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def wire_factory(fake: FakeBackend, tmp_path):
    state: dict[str, Any] = {"old": None, "registries": []}

    def _wire(**overrides: Any) -> tuple[Settings, SessionRegistry]:
        settings = _base_settings(tmp_path, **overrides)
        registry = SessionRegistry(
            settings, backend_factory=lambda _s, _a: fake
        )
        if state["old"] is None:
            state["old"] = (server._settings, server._registry, server._audit)
        server._settings = settings
        server._registry = registry
        server._audit = AuditLogger(settings.audit_dir, settings.audit_enabled)
        state["registries"].append(registry)
        return settings, registry

    yield _wire
    for registry in state["registries"]:
        registry.close_all()
    if state["old"] is not None:
        server._settings, server._registry, server._audit = state["old"]


@pytest.fixture
def wire(wire_factory) -> Settings:
    settings, _registry = wire_factory()
    return settings
