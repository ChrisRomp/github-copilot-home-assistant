"""Discoverable diagnostics expose status without private entry contents."""

import importlib
import json
from types import SimpleNamespace

import pytest
from homeassistant.helpers import llm

from custom_components.github_copilot.const import DOMAIN


@pytest.mark.parametrize("state", ["missing", "unstarted", "started", "no_backend"])
async def test_diagnostics_platform_returns_only_safe_status(state, monkeypatch):
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: [], raising=False)
    diagnostics = importlib.import_module(
        "custom_components.github_copilot.diagnostics"
    )
    entry = SimpleNamespace(
        entry_id="entry",
        data={
            "auth_method": "oauth",
            "access_token": "private-access-token",
            "refresh_token": "private-refresh-token",
            "account_id": "private-account",
        },
        options={
            "model": "selected-model",
            "enable_device_control": True,
            "prompt": "private-system-prompt",
            "enable_shared_memory": True,
        },
    )
    runtime = SimpleNamespace(
        memory=SimpleNamespace(
            count=3, facts=["private-fact"], source="private-source"
        ),
        is_started=state == "started",
        backend=(
            None
            if state == "no_backend"
            else SimpleNamespace(
                active_model="active-model", messages=["private-conversation"]
            )
        ),
    )
    hass = SimpleNamespace(
        data={} if state == "missing" else {DOMAIN: {"entry": runtime}}
    )
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert result == {
        "auth_method": "oauth",
        "has_access_token": True,
        "selected_model": "selected-model",
        "active_model": (
            None if state in ("missing", "no_backend") else "active-model"
        ),
        "ai_task_model": "selected-model",
        "active_ai_task_model": None,
        "ai_task_timeout": 180,
        "auto_model_available": False,
        "image_input_verified": True,
        "image_generation_verified": True,
        "image_host_budget_verified": True,
        "native_image_model": None,
        "native_image_model_availability": None,
        "decision_model": None,
        "native_decision_model": None,
        "device_control_enabled": True,
        "home_assistant_api_enabled": False,
        "spook_api_enabled": False,
        "spook_api_registered": False,
        "other_apis_all_enabled": False,
        "other_apis_selected": 0,
        "other_apis_registered": 0,
        "runtime_started": state == "started",
        "shared_memory_enabled": True,
        "shared_memory_count": None if state == "missing" else 3,
    }
    assert "private-" not in json.dumps(result)


async def test_diagnostics_handles_missing_optional_entry_values(monkeypatch):
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: [], raising=False)
    from custom_components.github_copilot.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    result = await async_get_config_entry_diagnostics(
        SimpleNamespace(data={}),
        SimpleNamespace(entry_id="entry", data={}, options={}),
    )
    assert result == {
        "auth_method": None,
        "has_access_token": False,
        "selected_model": None,
        "active_model": None,
        "ai_task_model": None,
        "active_ai_task_model": None,
        "ai_task_timeout": 180,
        "auto_model_available": False,
        "image_input_verified": True,
        "image_generation_verified": True,
        "image_host_budget_verified": True,
        "native_image_model": None,
        "native_image_model_availability": None,
        "decision_model": None,
        "native_decision_model": None,
        "device_control_enabled": False,
        "home_assistant_api_enabled": False,
        "spook_api_enabled": False,
        "spook_api_registered": False,
        "other_apis_all_enabled": False,
        "other_apis_selected": 0,
        "other_apis_registered": 0,
        "runtime_started": False,
        "shared_memory_enabled": False,
        "shared_memory_count": None,
    }


async def test_diagnostics_reports_configured_and_resolved_decision_model(monkeypatch):
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: [], raising=False)
    diagnostics = importlib.import_module(
        "custom_components.github_copilot.diagnostics"
    )
    entry = SimpleNamespace(
        entry_id="entry",
        data={"auth_method": "pat"},
        options={"model": "selected-model", "decision_model": "decision-fast"},
        runtime_data=SimpleNamespace(
            client=object(),
            backend=None,
            is_started=True,
            image_model=lambda: None,
            image_model_availability=lambda: None,
            decision_model=lambda preferred_id=None: SimpleNamespace(
                id=preferred_id or "decision-default"
            ),
        ),
    )
    payload = await diagnostics.async_get_config_entry_diagnostics(
        SimpleNamespace(data={DOMAIN: {"entry": entry.runtime_data}}),
        entry,
    )
    assert payload["decision_model"] == "decision-fast"
    assert payload["native_decision_model"] == "decision-fast"


async def test_diagnostics_reports_auto_model_availability(monkeypatch):
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: [], raising=False)
    diagnostics = importlib.import_module(
        "custom_components.github_copilot.diagnostics"
    )
    free_auto = SimpleNamespace(
        default_tier="balance",
        tiers=[
            SimpleNamespace(
                id="balance",
                status=SimpleNamespace(enabled=True, picker_visible=True),
            )
        ],
    )
    entry = SimpleNamespace(
        entry_id="entry",
        data={"auth_method": "pat"},
        options={"model": "auto"},
    )
    runtime = SimpleNamespace(
        is_started=True,
        backend=SimpleNamespace(active_model="auto"),
        _models=[],
        auto_metadata=free_auto,
    )
    payload = await diagnostics.async_get_config_entry_diagnostics(
        SimpleNamespace(data={DOMAIN: {"entry": runtime}}),
        entry,
    )
    assert payload["auto_model_available"] is True

    runtime._models = [
        SimpleNamespace(id="auto", policy=SimpleNamespace(state="disabled"))
    ]
    disabled_payload = await diagnostics.async_get_config_entry_diagnostics(
        SimpleNamespace(data={DOMAIN: {"entry": runtime}}),
        entry,
    )
    assert disabled_payload["auto_model_available"] is False
