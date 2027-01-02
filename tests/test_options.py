"""Options selection tests with the HA flow boundary replaced by a double."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import voluptuous as vol
from homeassistant.const import CONF_LLM_HASS_API, CONF_PROMPT

from custom_components.github_copilot.const import (
    CONF_ALLOW_ALL_SATELLITES,
    CONF_ALLOWED_SATELLITES,
    CONF_ENABLE_DEVICE_CONTROL,
    CONF_ENABLE_HOME_ASSISTANT_API,
    CONF_MODEL,
    CONF_MODEL_BILLING,
    DOMAIN,
)


@pytest.fixture
def options_setup(ha_boundary):
    module = ha_boundary.load("config_flow")
    entry = SimpleNamespace(
        entry_id="entry",
        options={
            CONF_MODEL: "gpt-6-sol",
            "ai_task_model": "gpt-6-sol",
            "ai_task_timeout": 180,
            CONF_PROMPT: "Previous instructions",
            CONF_ENABLE_DEVICE_CONTROL: True,
            "enable_shared_memory": False,
            CONF_LLM_HASS_API: ["assist"],
        },
        data={
            "account_id": "123",
            "access_token": "test-token",
            CONF_MODEL_BILLING: {"model": "gpt-6-sol", "multiplier": 1.0},
            "ai_task_model_billing": {"model": "gpt-6-sol", "multiplier": 0.5},
        },
    )
    runtime = SimpleNamespace(
        is_started=True,
        async_list_models=AsyncMock(
            return_value=[
                SimpleNamespace(id="gpt-6-sol"),
                SimpleNamespace(id="gpt-6.1-sol"),
            ]
        ),
    )
    flow = module.GitHubCopilotOptionsFlow(entry)
    flow.hass = SimpleNamespace(
        data={DOMAIN: {entry.entry_id: runtime}},
        config_entries=SimpleNamespace(
            async_update_entry=Mock(
                side_effect=lambda entry, *, data: setattr(entry, "data", data)
            )
        ),
    )
    return SimpleNamespace(flow=flow, entry=entry, runtime=runtime)


@pytest.mark.parametrize("multiplier", [0.0, 0.5])
async def test_prompt_edit_preserves_unchanged_model_billing(options_setup, multiplier):
    setup = options_setup
    snapshot = {"model": "gpt-6-sol", "multiplier": multiplier}
    setup.entry.data[CONF_MODEL_BILLING] = snapshot
    original_data = dict(setup.entry.data)
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"]({CONF_PROMPT: "Updated instructions"})

    result = await setup.flow.async_step_init(submitted)

    assert result["data"] == {
        CONF_MODEL: "gpt-6-sol",
        "ai_task_model": "gpt-6-sol",
        "ai_task_timeout": 180,
        CONF_ENABLE_DEVICE_CONTROL: True,
        CONF_ALLOW_ALL_SATELLITES: False,
        CONF_ALLOWED_SATELLITES: [],
        CONF_LLM_HASS_API: ["assist"],
        CONF_PROMPT: "Updated instructions",
        "enable_shared_memory": False,
    }
    assert setup.entry.data == original_data
    setup.flow.hass.config_entries.async_update_entry.assert_called_once()


@pytest.mark.parametrize("snapshot_model", ["gpt-6-sol", "gpt-6.1-sol"])
async def test_changed_model_without_billing_resets_snapshot(
    options_setup, snapshot_model
):
    setup = options_setup
    setup.entry.data[CONF_MODEL_BILLING]["model"] = snapshot_model
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"]({CONF_MODEL: "gpt-6.1-sol"})

    result = await setup.flow.async_step_init(submitted)

    assert result["data"][CONF_MODEL] == "gpt-6.1-sol"
    assert setup.entry.data[CONF_MODEL_BILLING] == {
        "model": "gpt-6.1-sol",
        "multiplier": None,
    }
    assert setup.entry.data["account_id"] == "123"
    assert setup.entry.data["access_token"] == "test-token"


@pytest.mark.parametrize("selected_model", ["gpt-6-sol", "gpt-6.1-sol"])
@pytest.mark.parametrize("multiplier", [0.0, 0.5, 2.0])
async def test_fresh_billing_replaces_snapshot(
    options_setup, selected_model, multiplier
):
    setup = options_setup
    setup.runtime.async_list_models.return_value = [
        SimpleNamespace(
            id=selected_model,
            billing=SimpleNamespace(multiplier=multiplier),
        )
    ]
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"]({CONF_MODEL: selected_model})

    await setup.flow.async_step_init(submitted)

    assert setup.entry.data[CONF_MODEL_BILLING] == {
        "model": selected_model,
        "multiplier": multiplier,
    }


@pytest.mark.parametrize(
    "snapshot",
    [
        {},
        {"model": "gpt-6.1-sol", "multiplier": 1.0},
        {"model": "gpt-6-sol", "multiplier": None},
        {"model": "gpt-6-sol", "multiplier": True},
        {"model": "gpt-6-sol", "multiplier": -1.0},
        {"model": "gpt-6-sol", "multiplier": float("inf")},
        {"model": "gpt-6-sol", "multiplier": float("nan")},
        {"model": "gpt-6-sol", "multiplier": "1.0"},
    ],
)
async def test_invalid_or_mismatched_billing_is_not_preserved(options_setup, snapshot):
    setup = options_setup
    setup.entry.data[CONF_MODEL_BILLING] = snapshot
    form = await setup.flow.async_step_init()

    await setup.flow.async_step_init(
        form["data_schema"]({CONF_PROMPT: "Updated instructions"})
    )

    assert setup.entry.data[CONF_MODEL_BILLING] == {
        "model": "gpt-6-sol",
        "multiplier": None,
    }


@pytest.mark.parametrize("prompt_input", [{}, {CONF_PROMPT: ""}])
@pytest.mark.parametrize("device_control_enabled", [False, True])
async def test_optional_prompt_can_be_cleared(
    options_setup, prompt_input, device_control_enabled
):
    setup = options_setup
    setup.entry.options[CONF_ENABLE_DEVICE_CONTROL] = device_control_enabled
    form = await setup.flow.async_step_init()
    prompt_field = next(key for key in form["data_schema"].schema if key == CONF_PROMPT)
    assert prompt_field.description == {"suggested_value": "Previous instructions"}
    submitted = form["data_schema"](prompt_input)

    result = await setup.flow.async_step_init(submitted)

    assert result["data"].get(CONF_PROMPT, "") == ""
    assert (CONF_PROMPT in result["data"]) == (CONF_PROMPT in prompt_input)
    assert result["data"][CONF_ENABLE_DEVICE_CONTROL] is device_control_enabled
    assert result["data"][CONF_LLM_HASS_API] == (
        ["assist"] if device_control_enabled else None
    )


@pytest.mark.parametrize("device_control", [False, True])
@pytest.mark.parametrize("administrator_tools", [False, True])
async def test_option_changes_preserve_independent_api_selection(
    options_setup, ha_boundary, monkeypatch, device_control, administrator_tools
):
    monkeypatch.setattr(
        ha_boundary.llm, "LLM_API_HOME_ASSISTANT", "homeassistant", raising=False
    )
    setup = options_setup
    form = await setup.flow.async_step_init()
    assert form["data_schema"]({})[CONF_ENABLE_HOME_ASSISTANT_API] is False
    result = await setup.flow.async_step_init(
        form["data_schema"](
            {
                CONF_ENABLE_DEVICE_CONTROL: device_control,
                CONF_ENABLE_HOME_ASSISTANT_API: administrator_tools,
            }
        )
    )

    expected_apis = []
    if device_control:
        expected_apis.append("assist")
    if administrator_tools:
        expected_apis.append("homeassistant")
    assert result["data"][CONF_LLM_HASS_API] == (expected_apis or None)
    assert result["data"][CONF_ENABLE_HOME_ASSISTANT_API] is administrator_tools


async def test_satellite_options_store_registry_ids_and_preserve_selection(
    options_setup, ha_boundary, monkeypatch
):
    bedroom = SimpleNamespace(
        id="stable-bedroom-id",
        domain="assist_satellite",
        entity_id="assist_satellite.bedroom",
        disabled_by=None,
    )
    office = SimpleNamespace(
        id="stable-office-id",
        domain="assist_satellite",
        entity_id="assist_satellite.office",
    )
    registry = SimpleNamespace(
        entities={"bedroom": bedroom, "office": office},
        async_get=Mock(
            side_effect=lambda entity_id: {
                bedroom.entity_id: bedroom,
                office.entity_id: office,
            }.get(entity_id)
        ),
    )
    monkeypatch.setattr(
        sys.modules["homeassistant.helpers"],
        "entity_registry",
        SimpleNamespace(async_get=Mock(return_value=registry)),
        raising=False,
    )
    setup = options_setup
    setup.entry.options[CONF_ALLOWED_SATELLITES] = [bedroom.id]
    form = await setup.flow.async_step_init()
    field = next(
        key for key in form["data_schema"].schema if key == CONF_ALLOWED_SATELLITES
    )
    assert field.description == {"suggested_value": [bedroom.entity_id]}
    submitted = form["data_schema"]({CONF_ALLOWED_SATELLITES: [bedroom.entity_id]})
    assert submitted[CONF_ALLOWED_SATELLITES] == [bedroom.entity_id]
    assert submitted[CONF_ALLOW_ALL_SATELLITES] is False

    submitted[CONF_ALLOW_ALL_SATELLITES] = True
    submitted[CONF_ALLOWED_SATELLITES] = [office.entity_id]
    result = await setup.flow.async_step_init(submitted)

    assert result["data"][CONF_ALLOW_ALL_SATELLITES] is True
    assert result["data"][CONF_ALLOWED_SATELLITES] == [office.id]


async def test_options_can_clear_last_satellite_and_preserve_disabled_selection(
    options_setup, monkeypatch
):
    setup = options_setup
    bedroom = SimpleNamespace(
        id="stable-bedroom-id",
        domain="assist_satellite",
        entity_id="assist_satellite.bedroom",
        disabled_by="user",
    )
    registry = SimpleNamespace(
        entities={"bedroom": bedroom},
        async_get=Mock(return_value=bedroom),
    )
    monkeypatch.setattr(
        sys.modules["homeassistant.helpers"],
        "entity_registry",
        SimpleNamespace(async_get=Mock(return_value=registry)),
        raising=False,
    )
    setup.entry.options[CONF_ALLOWED_SATELLITES] = [bedroom.id]

    form = await setup.flow.async_step_init()
    field = next(
        key for key in form["data_schema"].schema if key == CONF_ALLOWED_SATELLITES
    )
    assert field.description == {"suggested_value": [bedroom.entity_id]}
    initial = form["data_schema"]({CONF_ALLOWED_SATELLITES: [bedroom.entity_id]})
    preserved = await setup.flow.async_step_init(initial)
    assert preserved["data"][CONF_ALLOWED_SATELLITES] == [bedroom.id]

    form = await setup.flow.async_step_init()
    result = await setup.flow.async_step_init(form["data_schema"]({}))

    assert result["data"][CONF_ALLOWED_SATELLITES] == []


@pytest.mark.parametrize("enabled", [False, True])
async def test_shared_memory_option_is_independent_and_round_trips(
    options_setup, enabled
):
    setup = options_setup
    setup.entry.options.update(
        enable_shared_memory=enabled, enable_device_control=False
    )
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"]({})
    assert submitted["enable_shared_memory"] is enabled
    result = await setup.flow.async_step_init(submitted)
    assert result["data"]["enable_shared_memory"] is enabled
    assert result["data"][CONF_LLM_HASS_API] is None


async def test_downgrade_allows_disabling_unavailable_administrator_tools(
    options_setup,
):
    setup = options_setup
    setup.entry.options[CONF_ENABLE_HOME_ASSISTANT_API] = True
    form = await setup.flow.async_step_init()
    assert form["data_schema"]({})[CONF_ENABLE_HOME_ASSISTANT_API] is True
    rejected = await setup.flow.async_step_init(form["data_schema"]({}))
    assert rejected["errors"] == {
        CONF_ENABLE_HOME_ASSISTANT_API: "home_assistant_api_unavailable"
    }
    setup.flow.hass.config_entries.async_update_entry.assert_not_called()
    result = await setup.flow.async_step_init(
        rejected["data_schema"]({CONF_ENABLE_HOME_ASSISTANT_API: False})
    )
    assert result["data"][CONF_LLM_HASS_API] == ["assist"]
    assert result["data"][CONF_ENABLE_HOME_ASSISTANT_API] is False


@pytest.mark.parametrize(
    ("saved", "available", "expected", "error"),
    [
        ("claude-sonnet-4.5", ["claude-sonnet-4.5"], "claude-sonnet-4.5", None),
        (
            "claude-sonnet-4.5",
            ["claude-opus-6", "claude-sonnet-5"],
            "claude-sonnet-5",
            "model_unavailable_fallback",
        ),
        ("claude-sonnet-4.5", ["gpt-6-sol"], "gpt-6-sol", "model_unavailable"),
    ],
)
async def test_options_default_is_always_selectable(
    ha_boundary, saved, available, expected, error
):
    module = ha_boundary.load("config_flow")
    entry = SimpleNamespace(entry_id="entry", options={CONF_MODEL: saved}, data={})
    flow = module.GitHubCopilotOptionsFlow(entry)
    runtime = SimpleNamespace(
        is_started=True,
        async_list_models=AsyncMock(
            return_value=[SimpleNamespace(id=model_id) for model_id in available]
        ),
    )
    flow.hass = SimpleNamespace(data={DOMAIN: {"entry": runtime}})
    form = await flow.async_step_init()
    runtime.async_list_models.assert_awaited_once_with(force_refresh=True)
    values = form["data_schema"]({})
    assert values[CONF_MODEL] == expected
    assert form["errors"] == (
        {"base": error, "ai_task_model": "task_model_unavailable"} if error else {}
    )
    if error:
        assert form["description_placeholders"]["model"] == saved
        with pytest.raises(vol.Invalid):
            form["data_schema"]({CONF_MODEL: saved})


async def test_reopening_options_refreshes_models_and_empty_list_aborts(ha_boundary):
    module = ha_boundary.load("config_flow")
    entry = SimpleNamespace(entry_id="entry", options={CONF_MODEL: "gpt-6-sol"})
    runtime = SimpleNamespace(
        is_started=True,
        async_list_models=AsyncMock(
            side_effect=[[SimpleNamespace(id="gpt-6-sol")], []]
        ),
    )
    for expected in ("form", "abort"):
        flow = module.GitHubCopilotOptionsFlow(entry)
        flow.hass = SimpleNamespace(data={DOMAIN: {"entry": runtime}})
        result = await flow.async_step_init()
        assert result["type"] == expected
    assert result["reason"] == "no_models"
    assert runtime.async_list_models.await_count == 2


async def test_options_reports_discovery_quota(ha_boundary):
    module = ha_boundary.load("config_flow")
    flow = module.GitHubCopilotOptionsFlow(
        SimpleNamespace(entry_id="entry", options={CONF_MODEL: "gpt-6-sol"})
    )
    runtime = SimpleNamespace(
        is_started=True,
        async_list_models=AsyncMock(side_effect=RuntimeError("Quota exceeded")),
    )
    flow.hass = SimpleNamespace(data={DOMAIN: {"entry": runtime}})
    assert await flow.async_step_init() == {"type": "abort", "reason": "quota_exceeded"}


async def test_conversation_model_change_does_not_change_task_model(options_setup):
    setup = options_setup
    form = await setup.flow.async_step_init()
    result = await setup.flow.async_step_init(
        form["data_schema"]({CONF_MODEL: "gpt-6.1-sol", "ai_task_timeout": 240})
    )
    assert result["data"]["ai_task_model"] == "gpt-6-sol"
    assert result["data"]["ai_task_timeout"] == 240
    assert setup.entry.data["ai_task_model_billing"]["model"] == "gpt-6-sol"


@pytest.mark.parametrize("timeout", [0, -1, "invalid"])
async def test_invalid_task_timeout_is_rejected(options_setup, timeout):
    form = await options_setup.flow.async_step_init()
    with pytest.raises(vol.Invalid):
        form["data_schema"]({"ai_task_timeout": timeout})


async def test_mcp_servers_bind_entries_keep_unloaded_and_reselect_replaced(
    options_setup, monkeypatch
):
    class ModelContextProtocolAPI:
        name = "Notes"

        def __init__(self, api_id, entry_id):
            self.id = api_id
            self.coordinator = SimpleNamespace(
                config_entry=SimpleNamespace(entry_id=entry_id)
            )

    ModelContextProtocolAPI.__module__ = "homeassistant.components.mcp"
    llm = sys.modules["homeassistant.helpers.llm"]
    apis = [
        ModelContextProtocolAPI("mcp-notes", "entry-new"),
        ModelContextProtocolAPI("mcp-fresh", "entry-fresh"),
    ]
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: apis, raising=False)
    setup = options_setup
    setup.entry.options.update(
        mcp_servers=["mcp-offline", "mcp-notes"],
        mcp_write_servers=["mcp-notes"],
        mcp_server_entries={"mcp-offline": "entry-offline", "mcp-notes": "entry-old"},
    )
    form = await setup.flow.async_step_init()
    suggested = {
        str(key): key.description["suggested_value"]
        for key in form["data_schema"].schema
        if str(key) in ("mcp_servers", "mcp_write_servers")
    }

    # The replaced mcp-notes entry is not preselected; mcp-offline keeps its grant.
    assert suggested == {"mcp_servers": ["mcp-offline"], "mcp_write_servers": []}
    submitted = form["data_schema"](
        {
            "mcp_servers": ["mcp-offline", "mcp-fresh"],
            "mcp_write_servers": ["mcp-notes", "mcp-offline"],
        }
    )

    result = await setup.flow.async_step_init(submitted)

    assert result["data"]["mcp_servers"] == ["mcp-offline", "mcp-fresh"]
    assert result["data"]["mcp_write_servers"] == ["mcp-offline"]
    assert result["data"]["mcp_server_entries"] == {
        "mcp-offline": "entry-offline",
        "mcp-fresh": "entry-fresh",
    }
    with pytest.raises(vol.Invalid):
        form["data_schema"]({"mcp_servers": ["mcp-unknown"]})


def _mcp_api(api_id, entry_id):
    class ModelContextProtocolAPI:
        name = api_id

    ModelContextProtocolAPI.__module__ = "homeassistant.components.mcp"
    api = ModelContextProtocolAPI()
    api.id = api_id
    api.coordinator = SimpleNamespace(config_entry=SimpleNamespace(entry_id=entry_id))
    return api


def _suggested(form, key):
    return next(
        marker.description["suggested_value"]
        for marker in form["data_schema"].schema
        if str(marker) == key
    )


async def test_mcp_entry_replaced_while_form_is_open_must_be_reselected(
    options_setup, monkeypatch
):
    llm = sys.modules["homeassistant.helpers.llm"]
    apis = [_mcp_api("mcp-notes", "entry-old"), _mcp_api("mcp-offline", "entry-x")]
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: list(apis), raising=False)
    setup = options_setup
    setup.entry.options.update(
        mcp_servers=["mcp-notes", "mcp-offline"],
        mcp_write_servers=["mcp-notes", "mcp-offline"],
        mcp_server_entries={"mcp-notes": "entry-old", "mcp-offline": "entry-off"},
    )
    apis.pop()  # mcp-offline is not loaded when the form opens.
    form = await setup.flow.async_step_init()
    assert _suggested(form, "mcp_servers") == ["mcp-notes", "mcp-offline"]
    submitted = form["data_schema"](
        {
            "mcp_servers": ["mcp-notes", "mcp-offline"],
            "mcp_write_servers": ["mcp-notes", "mcp-offline"],
        }
    )
    # Both add-on entries are removed and set up again before Submit.
    apis[:] = [_mcp_api("mcp-notes", "entry-new"), _mcp_api("mcp-offline", "entry-y")]

    result = await setup.flow.async_step_init(submitted)

    assert result["type"] == "form"
    assert result["errors"] == {"base": "mcp_server_changed"}
    assert _suggested(result, "mcp_servers") == []
    setup.flow.hass.config_entries.async_update_entry.assert_not_called()
    resubmitted = result["data_schema"]({"mcp_servers": ["mcp-notes"]})
    saved = await setup.flow.async_step_init(resubmitted)
    assert saved["data"]["mcp_server_entries"] == {"mcp-notes": "entry-new"}


async def test_mcp_selections_survive_redisplay_after_admin_error(
    options_setup, monkeypatch
):
    llm = sys.modules["homeassistant.helpers.llm"]
    apis = [_mcp_api("mcp-notes", "entry-notes")]
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: apis, raising=False)
    setup = options_setup
    setup.entry.options.update(
        mcp_servers=["mcp-notes"],
        mcp_write_servers=["mcp-notes"],
        mcp_server_entries={"mcp-notes": "entry-notes"},
        enable_home_assistant_api=True,
    )
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"](
        {
            "mcp_servers": ["mcp-notes"],
            "mcp_write_servers": ["mcp-notes"],
            "enable_home_assistant_api": True,
        }
    )

    result = await setup.flow.async_step_init(submitted)

    assert result["errors"] == {
        "enable_home_assistant_api": "home_assistant_api_unavailable"
    }
    assert _suggested(result, "mcp_servers") == ["mcp-notes"]
    assert _suggested(result, "mcp_write_servers") == ["mcp-notes"]

    # A replacement found during the same submit is reported, not just dropped.
    apis[:] = [_mcp_api("mcp-notes", "entry-new")]
    result = await setup.flow.async_step_init(submitted)
    assert result["errors"] == {
        "enable_home_assistant_api": "home_assistant_api_unavailable",
        "base": "mcp_server_changed",
    }


async def test_mcp_caller_options_are_saved_only_with_a_selected_server(
    options_setup, monkeypatch
):
    llm = sys.modules["homeassistant.helpers.llm"]
    apis = [_mcp_api("mcp-notes", "entry-notes")]
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: apis, raising=False)
    module = sys.modules[type(options_setup.flow).__module__]
    monkeypatch.setattr(
        module,
        "_satellite_registry_ids",
        lambda hass, ids: ["reg-" + item.split(".")[-1] for item in ids or []],
    )
    monkeypatch.setattr(
        module,
        "selected_satellite_entity_ids",
        lambda hass, ids: ["assist_satellite." + item[4:] for item in ids],
    )
    setup = options_setup
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"](
        {
            "mcp_servers": ["mcp-notes"],
            "mcp_allow_users": True,
            "mcp_satellites": ["assist_satellite.kitchen"],
        }
    )
    result = await setup.flow.async_step_init(submitted)
    assert result["data"]["mcp_allow_users"] is True
    assert result["data"]["mcp_satellites"] == ["reg-kitchen"]

    setup.entry.options = result["data"]
    form = await setup.flow.async_step_init()
    cleared = form["data_schema"](
        {
            "mcp_servers": [],
            "mcp_allow_users": True,
            "mcp_satellites": ["assist_satellite.kitchen"],
        }
    )
    result = await setup.flow.async_step_init(cleared)
    assert "mcp_allow_users" not in result["data"]
    assert "mcp_satellites" not in result["data"]


def _spook_api():
    class SpookAPI:
        id = "spook"
        name = "Spook"

    SpookAPI.__module__ = "custom_components.spook.llm_tools.base"
    return SpookAPI()


def _field_names(form):
    return {str(key) for key in form["data_schema"].schema}


async def test_spook_option_needs_spook_and_is_recorded_for_its_repair(
    options_setup, monkeypatch
):
    llm = sys.modules["homeassistant.helpers.llm"]
    apis = []
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: apis, raising=False)
    monkeypatch.setattr(llm, "LLM_API_HOME_ASSISTANT", "homeassistant", raising=False)
    flow_module = sys.modules[type(options_setup.flow).__module__]
    monkeypatch.setattr(
        flow_module, "_satellite_registry_ids", lambda hass, ids: list(ids)
    )
    monkeypatch.setattr(
        flow_module, "selected_satellite_entity_ids", lambda hass, ids: list(ids)
    )
    setup = options_setup
    setup.entry.options[CONF_ENABLE_HOME_ASSISTANT_API] = True

    # Without Spook there is nothing to choose, and no MCP server is not needed.
    form = await setup.flow.async_step_init()
    assert "enable_spook_api" not in _field_names(form)
    assert "mcp_satellites" not in _field_names(form)

    apis.append(_spook_api())
    form = await setup.flow.async_step_init()
    assert {"enable_spook_api", "mcp_satellites"} <= _field_names(form)
    assert "mcp_allow_users" not in _field_names(form)
    # Home Assistant rejects literal URLs in translations, so the link is passed in.
    component = Path(__file__).parents[1] / "custom_components/github_copilot"
    for filename in ("strings.json", "translations/en.json"):
        translations = json.loads((component / filename).read_text())
        text = translations["options"]["step"]["init"]["data_description"][
            "enable_spook_api"
        ]
        assert "://" not in text
        assert "(https://spook.boo/ai-agents)" in text.format(
            **form["description_placeholders"]
        )
    submitted = form["data_schema"]({})
    assert submitted["enable_spook_api"] is False
    submitted.update(enable_spook_api=True, mcp_satellites=["reg-kitchen"])

    # Spook's repair looks for it next to Home Assistant's API in `llm_hass_api`.
    result = await setup.flow.async_step_init(submitted)
    assert result["data"]["enable_spook_api"] is True
    assert result["data"][CONF_LLM_HASS_API] == ["assist", "homeassistant", "spook"]
    assert result["data"]["mcp_satellites"] == ["reg-kitchen"]

    # Spook was removed while the form was open: turning it on is refused.
    setup.entry.options.pop("enable_spook_api", None)
    apis.clear()
    result = await setup.flow.async_step_init(submitted)
    assert result["errors"] == {"enable_spook_api": "spook_unavailable"}

    # A saved choice stays editable and savable while Spook is not loaded.
    setup.entry.options["enable_spook_api"] = True
    form = await setup.flow.async_step_init()
    assert "enable_spook_api" in _field_names(form)
    result = await setup.flow.async_step_init(submitted)
    assert result["data"]["enable_spook_api"] is True

    submitted["enable_spook_api"] = False
    result = await setup.flow.async_step_init(submitted)
    assert "enable_spook_api" not in result["data"]
    assert "spook" not in result["data"][CONF_LLM_HASS_API]
    assert "mcp_satellites" not in result["data"]


async def test_other_tool_sets_are_listed_as_registered_and_saved_when_on(
    options_setup, monkeypatch
):
    llm = sys.modules["homeassistant.helpers.llm"]
    apis = []
    monkeypatch.setattr(llm, "async_get_apis", lambda hass: apis, raising=False)
    setup = options_setup
    fields = {"llm_apis", "llm_apis_all"}

    labels = {}
    flow_module = sys.modules[type(setup.flow).__module__]
    real_options = flow_module._other_api_options

    def record_labels(hass, options):
        choices = real_options(hass, options)
        labels.clear()
        labels.update({choice["value"]: choice["label"] for choice in choices})
        return choices

    monkeypatch.setattr(flow_module, "_other_api_options", record_labels)

    form = await setup.flow.async_step_init()
    assert not fields & _field_names(form)

    apis += [
        SimpleNamespace(id="mqtt", name="MQTT", requires_admin=True),
        SimpleNamespace(id="custom", name="Custom"),
        SimpleNamespace(id="assist", name="Assist"),
    ]
    form = await setup.flow.async_step_init()
    assert labels == {"custom": "Custom", "mqtt": "MQTT (administrators only)"}
    submitted = form["data_schema"]({})
    assert submitted["llm_apis_all"] is False
    result = await setup.flow.async_step_init(dict(submitted))
    assert not fields & result["data"].keys()

    submitted.update(llm_apis=["mqtt"], llm_apis_all=True)
    result = await setup.flow.async_step_init(dict(submitted))
    assert result["data"]["llm_apis"] == ["mqtt"]
    assert result["data"]["llm_apis_all"] is True

    # A saved choice stays visible while its integration is not loaded.
    setup.entry.options.update(llm_apis=["mqtt"], llm_apis_all=True)
    apis.clear()
    form = await setup.flow.async_step_init()
    assert labels == {"mqtt": "mqtt (unavailable)"}
    assert fields <= _field_names(form)


async def test_options_decision_model_picker_preserves_and_falls_back(options_setup):
    setup = options_setup
    # Omitted when no decision models are available
    form = await setup.flow.async_step_init()
    assert "decision_model" not in _field_names(form)

    # Shown when decision models exist, defaulting to is_default=True
    setup.runtime.decision_models = [
        SimpleNamespace(id="decision-a", name="Decision A", is_default=False),
        SimpleNamespace(id="decision-b", name="Decision B", is_default=True),
    ]
    form = await setup.flow.async_step_init()
    assert "decision_model" in _field_names(form)
    submitted = form["data_schema"]({CONF_MODEL: "gpt-6-sol"})
    assert submitted["decision_model"] == "decision-b"

    # Preserves selected decision model
    result = await setup.flow.async_step_init(
        {**submitted, "decision_model": "decision-a"}
    )
    assert result["data"]["decision_model"] == "decision-a"

    # Falls back cleanly to current default if saved model disappears
    setup.entry.options["decision_model"] = "removed-decision"
    form = await setup.flow.async_step_init()
    submitted = form["data_schema"]({CONF_MODEL: "gpt-6-sol"})
    assert submitted["decision_model"] == "decision-b"


async def test_options_supports_copilot_free_auto_only_and_downgrade(options_setup):
    setup = options_setup
    free_auto = SimpleNamespace(
        default_tier="balance",
        tiers=[
            SimpleNamespace(
                id="balance",
                status=SimpleNamespace(enabled=True, picker_visible=True),
            )
        ],
    )
    setup.runtime.async_list_models.return_value = []
    setup.runtime.auto_metadata = free_auto

    # Existing Copilot Free configuration preserves "auto" cleanly.
    setup.entry.options[CONF_MODEL] = "auto"
    setup.entry.options.pop("ai_task_model", None)
    form = await setup.flow.async_step_init()
    assert form["type"] == "form"
    assert form["errors"] == {}
    assert setup.flow._model_options() == [
        {"label": "Copilot Fusion (Auto)", "value": "auto"}
    ]
    submitted = form["data_schema"]({})
    assert submitted[CONF_MODEL] == "auto"

    # Downgrade from paid model surfaces model_unavailable and offers Auto.
    setup.entry.options[CONF_MODEL] = "gpt-6-sol"
    downgraded_form = await setup.flow.async_step_init()
    assert downgraded_form["type"] == "form"
    assert downgraded_form["errors"]["base"] == "model_unavailable"
    downgraded_submitted = downgraded_form["data_schema"]({})
    assert downgraded_submitted[CONF_MODEL] == "auto"
