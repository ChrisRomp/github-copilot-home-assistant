"""Spook tool access against real HA, and against real Spook when it is available.

Spook refuses its own tools again on every call, so the integration may offer a
caller no more than Spook allows. The second test checks that against Spook's
source: set `HA_COPILOT_SPOOK_SRC` to a checkout of github.com/frenck/spook.
"""

import importlib
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("HA_COPILOT_HA_TESTS") != "1",
    reason="Requires the full pinned Home Assistant dependencies",
)


async def _real_hass(tmp_path):
    from homeassistant.auth import auth_manager_from_config
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = SimpleNamespace(async_wait_initialized=AsyncMock())
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await er.async_load(hass, load_empty=True)
    hass.auth = await auth_manager_from_config(hass, [], [])
    # The first user is the owner, which HA cannot deactivate.
    await hass.auth.async_create_user("Owner", group_ids=["system-admin"])
    admin = await hass.auth.async_create_user("Admin", group_ids=["system-admin"])
    member = await hass.auth.async_create_user("Member", group_ids=["system-users"])
    kitchen = er.async_get(hass).async_get_or_create(
        "assist_satellite", "test", "kitchen", suggested_object_id="kitchen"
    )
    return hass, admin, member, kitchen


def _context(user_id):
    from homeassistant.core import Context

    return SimpleNamespace(context=Context(user_id=user_id))


def _llm_context(user_id):
    from homeassistant.core import Context
    from homeassistant.helpers import llm

    return llm.LLMContext(
        platform="test",
        context=Context(user_id=user_id),
        language="en",
        assistant="conversation",
        device_id=None,
    )


def _fake_spook_api(hass, tools):
    """Register an administrator-only API shaped like Spook's `SpookAPI`."""
    from homeassistant.helpers import llm

    class SpookAPI(llm.API):
        async def async_get_api_instance(self, llm_context):
            return llm.APIInstance(
                api=self, api_prompt="", llm_context=llm_context, tools=tools
            )

    # Trust is decided by the providing module, as for the real class.
    SpookAPI.__module__ = "custom_components.spook.llm_tools.base"
    api = SpookAPI(hass=hass, id="spook", name="Spook", requires_admin=True)
    return api, llm.async_register_api(hass, api)


def _fake_tool(name, *, read_only, about_people=False):
    from homeassistant.helpers import llm

    class FakeTool(llm.Tool):
        annotations = llm.ToolAnnotations(
            read_only=read_only, destructive=not read_only
        )

        async def async_call(self, hass, tool_input, llm_context):
            return llm.ToolResult(data={"ran": self.name})

    tool = FakeTool()
    tool.name = name
    tool.integration = "spook"
    tool.about_people = about_people
    return tool


async def test_real_spook_api_is_admin_only_so_access_is_decided_by_the_integration(
    tmp_path,
):
    from homeassistant.exceptions import HomeAssistantError, Unauthorized
    from homeassistant.helpers import llm

    from custom_components.github_copilot.spook_tools import (
        CALLER_NOT_ALLOWED,
        SPOOK_DISABLED,
        SPOOK_FULL,
        SPOOK_LOOK_ONLY,
        SPOOK_UNAVAILABLE,
        TOOL_NOT_ALLOWED,
        _binding,
        async_call_spook_tool,
        async_spook_caller_status,
        async_spook_tools,
        registered_spook_api,
    )

    hass, admin, member, kitchen = await _real_hass(tmp_path)
    try:
        look = _fake_tool("spook__look", read_only=True)
        people = _fake_tool("spook__people", read_only=True, about_people=True)
        change = _fake_tool("spook__change", read_only=False)
        tools = [look, people, change]
        api, unregister = _fake_spook_api(hass, tools)
        assert registered_spook_api(hass) is api

        # HA itself refuses every caller that is not an administrator, which is
        # why the integration cannot just add "spook" to the selected APIs.
        for user_id in (None, member.id):
            with pytest.raises(Unauthorized):
                await llm.async_get_api(hass, "spook", _llm_context(user_id))
        assert await llm.async_get_api(hass, "spook", _llm_context(admin.id))

        options = {"enable_spook_api": True, "mcp_satellites": [kitchen.id]}

        async def status(user_id, satellite_id=None, *, is_task=False, **extra):
            return await async_spook_caller_status(
                hass,
                {**options, **extra},
                _context(user_id),
                satellite_id=satellite_id,
                is_task=is_task,
            )

        assert await status(admin.id) == SPOOK_FULL
        assert await status(None, kitchen.entity_id) == SPOOK_LOOK_ONLY
        # Spook refuses every tool for signed-in non-administrators, so the MCP
        # option for other users must not offer them.
        assert await status(member.id) == "user_not_allowed"
        assert await status(member.id, mcp_allow_users=True) == "user_not_allowed"
        assert await status(None) == "unrecognized_satellite"
        assert await status(None, "assist_satellite.other") == "unrecognized_satellite"
        assert await status(None, kitchen.entity_id, is_task=True) == (
            "task_without_user"
        )
        assert await status(admin.id, enable_spook_api=False) == "disabled"
        assert await status(None, kitchen.entity_id, mcp_satellites=[]) == (
            "satellite_not_allowed"
        )

        async def offered(user_id, access):
            spook = await async_spook_tools(hass, _llm_context(user_id), access)
            return spook, [b.tool.name for b in spook.bindings] if spook else []

        full, names = await offered(admin.id, SPOOK_FULL)
        assert names == ["spook__look", "spook__people", "spook__change"]
        looking, names = await offered(None, SPOOK_LOOK_ONLY)
        assert names == ["spook__look"]
        assert await offered(member.id, "user_not_allowed") == (None, [])

        def call(spook, tool, access, **extra):
            async def caller_access():
                return access

            return async_call_spook_tool(
                hass,
                lambda: {**options, **extra},
                spook,
                _binding(tool, spook.instance),
                {},
                "call-1",
                caller_access,
            )

        assert await call(full, change, SPOOK_FULL) == {"ran": "spook__change"}
        assert await call(looking, look, SPOOK_LOOK_ONLY) == {"ran": "spook__look"}
        # A write is not offered to a satellite, and stays refused if the same
        # request is downgraded after the tools were collected.
        for spook, tool, access in (
            (looking, change, SPOOK_LOOK_ONLY),
            (full, change, SPOOK_LOOK_ONLY),
            (full, people, SPOOK_LOOK_ONLY),
        ):
            with pytest.raises(HomeAssistantError, match=TOOL_NOT_ALLOWED):
                await call(spook, tool, access)
        with pytest.raises(HomeAssistantError, match=CALLER_NOT_ALLOWED):
            await call(full, change, "user_not_allowed")
        with pytest.raises(HomeAssistantError, match=SPOOK_DISABLED):
            await call(full, change, SPOOK_FULL, enable_spook_api=False)
        unregister()
        with pytest.raises(HomeAssistantError, match=SPOOK_UNAVAILABLE):
            await call(full, change, SPOOK_FULL)
        # Losing the API does not change who can access the chat's history.
        assert await status(admin.id) == SPOOK_FULL
        assert await status(member.id) == "user_not_allowed"
        assert await offered(admin.id, SPOOK_FULL) == (None, [])

        # Another integration that borrows the ID and class name is not Spook.
        class SpookAPI(llm.API):
            async def async_get_api_instance(self, llm_context):
                raise AssertionError("an impostor must not be called")

        llm.async_register_api(
            hass, SpookAPI(hass=hass, id="spook", name="Spook", requires_admin=True)
        )
        assert registered_spook_api(hass) is None
        assert await async_spook_tools(hass, _llm_context(admin.id), SPOOK_FULL) is None
    finally:
        await hass.async_stop()


def _load_real_spook_tools():
    source = os.environ.get("HA_COPILOT_SPOOK_SRC")
    if not source:
        pytest.skip("Set HA_COPILOT_SPOOK_SRC to a Spook checkout")
    # A broken checkout must not pass as a skip.
    assert (Path(source) / "custom_components" / "spook").is_dir(), (
        "HA_COPILOT_SPOOK_SRC is not a Spook checkout"
    )
    sys.path.append(source)
    base = importlib.import_module("custom_components.spook.llm_tools.base")
    for module_file in sorted(base.SPOOK_ROOT.rglob("ectoplasms/*/tools/*.py")):
        if module_file.name != "__init__.py":
            relative = str(module_file.relative_to(base.SPOOK_ROOT))[:-3]
            try:
                importlib.import_module(
                    f"custom_components.spook.{relative.replace('/', '.')}"
                )
            except ModuleNotFoundError as err:
                # Only Supervisor tools require this dependency; other import
                # failures must fail the contract test instead of hiding tools.
                if err.name != "aiohasupervisor" or not relative.startswith(
                    "ectoplasms/hassio/tools/"
                ):
                    raise

    def subclasses(cls):
        for subclass in cls.__subclasses__():
            yield subclass
            yield from subclasses(subclass)

    return [
        tool
        for tool in set(subclasses(base.AbstractSpookTool))
        if getattr(tool, "name", None) and not tool.__abstractmethods__
    ]


async def test_real_spook_api_filters_settings_and_dispatches_offered_tools(
    tmp_path, monkeypatch
):
    from homeassistant.helpers import llm

    from custom_components.github_copilot.spook_tools import (
        SPOOK_FULL,
        _binding,
        async_call_spook_tool,
        async_spook_tools,
    )

    _load_real_spook_tools()
    base = importlib.import_module("custom_components.spook.llm_tools.base")
    list_tool = importlib.import_module(
        "custom_components.spook.ectoplasms.zone.tools.list_zones"
    ).SpookTool
    write_tool = importlib.import_module(
        "custom_components.spook.ectoplasms.zone.tools.create_zone"
    ).SpookTool
    hass, admin, _, _ = await _real_hass(tmp_path)
    hass.config.components.add("zone")
    hass.data[base.DATA_TOOLS] = [list_tool, write_tool]
    # Spook's own class and defaults, so a setting it adds later is present here.
    settings = importlib.import_module("custom_components.spook.base.settings")
    agent_tools = settings.AgentTools(tools_off=frozenset({write_tool.name}))
    monkeypatch.setattr(
        base,
        "async_get_settings",
        lambda _hass: SimpleNamespace(agent_tools=agent_tools),
    )
    api = base.SpookAPI(hass=hass, id="spook", name="Spook", requires_admin=True)
    unregister = llm.async_register_api(hass, api)

    async def caller_access():
        return SPOOK_FULL

    try:
        # The real API applies Spook's settings before the integration receives
        # its catalog. Disabled tools never become SDK bindings.
        spook = await async_spook_tools(hass, _llm_context(admin.id), SPOOK_FULL)
        assert spook is not None
        assert [binding.tool.name for binding in spook.bindings] == [list_tool.name]

        dispatched = AsyncMock(return_value=llm.ToolResult(data={"ok": True}))
        monkeypatch.setattr(list_tool, "_async_run", dispatched)
        result = await async_call_spook_tool(
            hass,
            lambda: {"enable_spook_api": True},
            spook,
            _binding(spook.bindings[0].tool, spook.instance),
            {},
            "call-1",
            caller_access,
        )
        assert result["ok"] is True
        dispatched.assert_awaited_once()
    finally:
        unregister()
        await hass.async_stop()


async def test_real_spook_refuses_everything_the_integration_does_not_offer(tmp_path):
    from custom_components.github_copilot.spook_tools import (
        SPOOK_FULL,
        SPOOK_LOOK_ONLY,
        _binding,
        spook_tool_allowed,
    )

    tool_classes = _load_real_spook_tools()
    hass, admin, member, _ = await _real_hass(tmp_path)
    try:
        callers = {
            "administrator": (admin.id, SPOOK_FULL),
            "signed-in user": (member.id, "user_not_allowed"),
            "satellite": (None, SPOOK_LOOK_ONLY),
        }
        outcome = Counter()
        for tool_class in tool_classes:
            tool = tool_class.__new__(tool_class)
            # Names, schemas, and complete descriptions fit the integration budgets.
            assert _binding(tool, SimpleNamespace(custom_serializer=None)), tool.name
            for caller, (user_id, access) in callers.items():
                refusal = await tool._async_refusal(hass, _llm_context(user_id))
                offered = spook_tool_allowed(tool, access)
                # Offering exactly what Spook accepts keeps the model from being
                # handed tools that can only fail, and never widens access.
                assert offered == (refusal is None), (tool.name, caller)
                outcome[caller, offered] += 1
        assert len(tool_classes) >= 200
        assert outcome["administrator", True] == len(tool_classes)
        assert outcome["signed-in user", True] == 0
        # Writes and tools about people are the part of the catalog Spook keeps
        # from requests without a user, so no write grant could change that.
        assert 0 < outcome["satellite", True] < len(tool_classes)
    finally:
        await hass.async_stop()


def test_saved_selection_clears_spooks_own_repair():
    from custom_components.github_copilot.llm_api import saved_llm_apis

    _load_real_spook_tools()
    repair = importlib.import_module(
        "custom_components.spook.ectoplasms.spook.repairs.tools_not_selected"
    )

    def reported(options):
        entry = SimpleNamespace(
            entry_id="entry",
            domain="github_copilot",
            title="GitHub Copilot",
            data={},
            subentries={},
            options={"llm_hass_api": saved_llm_apis(options)},
        )
        return list(repair._without_spook(entry, "GitHub Copilot"))

    base = {"enable_device_control": True, "enable_home_assistant_api": True}
    # Home Assistant's API is selected: only Spook's option clears the repair.
    assert reported(base)
    assert reported({**base, "enable_spook_api": True}) == []
