"""Offer LLM tool sets that other integrations register with Home Assistant.

Integrations such as MQTT or KNX register their own LLM API. Nothing here names
one: the list comes from Home Assistant's registry on every request, so a new
integration or a new tool needs no change in this integration.

Each API is used through its own instance, like MCP and Spook. Home Assistant's
merged API refuses the whole set when one member needs an administrator, and one
unusable tool would block every other tool.

Home Assistant's own rule decides who may use an API the owner selected: one
marked `requires_admin` needs a signed-in administrator, and any other API is
available to every caller of the agent, like Assist's tools.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import probatio
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from .const import (
    CONF_LLM_APIS,
    CONF_LLM_APIS_ALL,
    OTHER_API_MAX_DEFINITION_BYTES,
    OTHER_API_MAX_DESCRIPTION,
    OTHER_API_MAX_INSPECTED,
    OTHER_API_MAX_PROMPT,
    OTHER_API_MAX_SCHEMA_BYTES,
    OTHER_API_MAX_TOOLS,
)
from .llm_api import ASSIST_API, HOME_ASSISTANT_API
from .mcp_tools import MAY_HAVE_COMPLETED, _bounded, is_mcp_api
from .schema import convert_tool_schema
from .spook_tools import is_spook_api

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

OTHER_ADMIN = "admin"
OTHER_STANDARD = "standard"
OTHER_ACCESS = (OTHER_ADMIN, OTHER_STANDARD)
OTHER_CONTEXT_SOURCE = "other_apis"
API_DISABLED = "This tool set is disabled for this agent."
API_UNAVAILABLE = "This tool set is unavailable in Home Assistant."
CALLER_NOT_ALLOWED = "This tool set is not available for this request."
CALL_FAILED = "The tool could not complete this request."
INVALID_ARGUMENTS = "The arguments are not valid for this tool."
TOOL_FAILED = "The tool reported an error." + MAY_HAVE_COMPLETED
PROMPT_TRUNCATED = (
    "\n[Incomplete: this guidance was cut because it exceeds the integration's limit.]"
)
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")
_UNSAFE_LABEL = re.compile(r"[^\w -]")
_MAX_LABEL = 64


@dataclass(frozen=True)
class OtherToolBinding:
    """One tool and the API instance that owns it."""

    sdk_name: str
    api: Any
    instance: Any
    tool: Any
    read_only: bool
    description: str
    parameters: dict[str, Any]
    definition_bytes: int


@dataclass(frozen=True)
class OtherTools:
    """Tools this request may use, and counts of what it cannot use."""

    bindings: list[OtherToolBinding] = field(default_factory=list)
    unavailable: int = 0
    skipped: int = 0


def registered_other_apis(hass: HomeAssistant) -> dict[str, Any]:
    """Return registered APIs that have no option of their own, keyed by ID.

    MCP servers and Spook keep their own settings and caller rules. They are
    recognized by class, because any integration can choose an API ID.
    """
    get_apis = getattr(llm, "async_get_apis", None)
    if get_apis is None:
        return {}
    return {
        api.id: api
        for api in get_apis(hass)
        if api.id not in (ASSIST_API, HOME_ASSISTANT_API)
        and not is_mcp_api(api)
        and not is_spook_api(api)
    }


def selected_other_apis(options: Mapping[str, Any]) -> list[str]:
    """Return the API IDs the owner chose by name."""
    return [api for api in options.get(CONF_LLM_APIS) or [] if isinstance(api, str)]


def other_apis_enabled(options: Mapping[str, Any]) -> bool:
    return bool(options.get(CONF_LLM_APIS_ALL) or selected_other_apis(options))


def other_api_selected(api_id: str, options: Mapping[str, Any]) -> bool:
    return bool(options.get(CONF_LLM_APIS_ALL)) or api_id in selected_other_apis(
        options
    )


def other_api_allowed(api: Any, access: str) -> bool:
    """Apply the API's own administrator requirement to this caller."""
    return access == OTHER_ADMIN or (
        access == OTHER_STANDARD and not getattr(api, "requires_admin", False)
    )


async def async_other_caller_status(
    hass: HomeAssistant, options: Mapping[str, Any], context: Any
) -> str:
    """Check caller access independently of which APIs are registered now."""
    if not other_apis_enabled(options):
        return "disabled"
    user_id = getattr(getattr(context, "context", None), "user_id", None)
    if user_id is None:
        return OTHER_STANDARD
    user = await hass.auth.async_get_user(user_id)
    if user is None or not getattr(user, "is_active", True):
        return "request_context_unavailable"
    return OTHER_ADMIN if user.is_admin else OTHER_STANDARD


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:8]


def other_sdk_name(api_id: str, tool_name: str) -> str:
    """Build a bounded, unique name, as `mcp_sdk_name` does for MCP tools."""
    safe = _UNSAFE_NAME.sub("_", tool_name)[:42]
    return f"api_{_short_hash(api_id)}_{_short_hash(tool_name)}_{safe}"


def _label(value: Any) -> str:
    return _UNSAFE_LABEL.sub("_", " ".join(str(value).split()))[:_MAX_LABEL]


def _binding(api: Any, instance: Any, tool: Any) -> OtherToolBinding | None:
    """Convert one tool, or return None when the SDK could not take it."""
    name = str(tool.name)
    description = (
        f'Tool from the "{_label(api.name)}" tool set in Home Assistant. '
        f"{tool.description or name}"
    )
    try:
        if len(description.encode()) > OTHER_API_MAX_DESCRIPTION:
            return None
        parameters = convert_tool_schema(
            tool.parameters, custom_serializer=instance.custom_serializer
        )
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            return None
        schema_bytes = len(json.dumps(parameters, default=str).encode())
    except (TypeError, ValueError):
        return None
    if schema_bytes > OTHER_API_MAX_SCHEMA_BYTES:
        return None
    sdk_name = other_sdk_name(api.id, name)
    size = len(
        json.dumps(
            {"name": sdk_name, "description": description, "parameters": parameters},
            default=str,
        ).encode()
    )
    annotations = getattr(tool, "annotations", None)
    return OtherToolBinding(
        sdk_name=sdk_name,
        api=api,
        instance=instance,
        tool=tool,
        read_only=bool(getattr(annotations, "read_only", False)),
        description=description,
        parameters=parameters,
        definition_bytes=size,
    )


async def async_other_tools(
    hass: HomeAssistant, options: Mapping[str, Any], llm_context: Any, access: str
) -> OtherTools:
    """Collect the tools of every selected API this caller may use."""
    if access not in OTHER_ACCESS:
        return OtherTools()
    apis = registered_other_apis(hass)
    unavailable = len(set(selected_other_apis(options)) - apis.keys())
    bindings: list[OtherToolBinding] = []
    inspected = skipped = definition_bytes = 0
    for api_id, api in sorted(apis.items()):
        if not other_api_selected(api_id, options) or not other_api_allowed(
            api, access
        ):
            continue
        try:
            # HA repeats its own administrator check here.
            instance = await llm.async_get_api(hass, api_id, llm_context)
            tools = list(instance.tools)
        except Exception as err:  # noqa: BLE001 - one bad API must not block the turn
            _LOGGER.debug(
                "Could not load an LLM API's tools: category=%s", type(err).__name__
            )
            unavailable += 1
            continue
        # HA dispatches by name to the first match, so a repeated name is ambiguous.
        counts = Counter(str(tool.name) for tool in tools)
        for tool in tools:
            if (
                counts[str(tool.name)] > 1
                or len(bindings) >= OTHER_API_MAX_TOOLS
                or inspected >= OTHER_API_MAX_INSPECTED
            ):
                skipped += 1
                continue
            inspected += 1
            binding = _binding(api, instance, tool)
            if (
                binding is None
                or definition_bytes + binding.definition_bytes
                > OTHER_API_MAX_DEFINITION_BYTES
            ):
                skipped += 1
                continue
            definition_bytes += binding.definition_bytes
            bindings.append(binding)
    return OtherTools(bindings, unavailable, skipped)


def other_request_notice(tools: OtherTools) -> str:
    """Return fixed text and counts for this turn; it never names an API."""
    parts = []
    if tools.unavailable:
        parts.append(
            f"{tools.unavailable} selected integration tool set(s) are unavailable "
            "right now."
        )
    if tools.skipped:
        parts.append(
            f"{tools.skipped} tool(s) from other integrations were skipped because "
            "they are unsupported or exceed the integration's limits."
        )
    if not parts:
        return ""
    return (
        "Home Assistant integration notice: "
        + " ".join(parts)
        + " If the request needs them, say so briefly, without technical details."
    )


def _binding_error(
    hass: HomeAssistant, options: Mapping[str, Any], api: Any, access: str
) -> str | None:
    """Return why this API may not be used now, or None when it may."""
    if access == "disabled" or not other_api_selected(api.id, options):
        return API_DISABLED
    if not other_api_allowed(api, access):
        return CALLER_NOT_ALLOWED
    if registered_other_apis(hass).get(api.id) is not api:
        return API_UNAVAILABLE
    return None


def other_context_result(
    hass: HomeAssistant, options: Mapping[str, Any], tools: OtherTools, access: str
) -> dict[str, Any]:
    """Return the guidance of each API still allowed, in equal bounded shares."""
    instances = {
        binding.api.id: binding.instance
        for binding in tools.bindings
        if _binding_error(hass, options, binding.api, access) is None
    }
    if not instances:
        raise HomeAssistantError("No tool set guidance is available.")
    share = OTHER_API_MAX_PROMPT // len(instances)
    content = []
    for instance in instances.values():
        text = str(getattr(instance, "api_prompt", "") or "")
        cut = len(text)
        while len(json.dumps(text[:cut]).encode()) > share:
            # Escaping can multiply the size, so shrink in proportion to it.
            cut = min(cut - 1, cut * share // len(json.dumps(text[:cut]).encode()))
        content.append(
            {
                "tool_set": _label(instance.api.name),
                "guidance": text if cut == len(text) else text[:cut] + PROMPT_TRUNCATED,
            }
        )
    return {"source": OTHER_CONTEXT_SOURCE, "content": content}


async def async_call_other_tool(
    hass: HomeAssistant,
    get_options: Callable[[], Mapping[str, Any]],
    binding: OtherToolBinding,
    arguments: dict[str, Any],
    call_id: str,
    caller_access: Callable[[], Awaitable[str]],
    on_write: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Recheck the caller, the option and the registration, then call the tool."""
    access = await caller_access()
    if error := _binding_error(hass, get_options(), binding.api, access):
        raise HomeAssistantError(error)
    if on_write is not None and not binding.read_only:
        on_write()
    warning = "" if binding.read_only else MAY_HAVE_COMPLETED
    try:
        result = await binding.instance.async_call_tool(
            llm.ToolInput(
                tool_name=binding.tool.name,
                tool_args=arguments,
                id=call_id,
                external=True,
            )
        )
    except (vol.Invalid, probatio.Invalid):
        return {
            "error": "invalid_arguments",
            "error_text": INVALID_ARGUMENTS + warning,
        }
    except Exception as err:  # noqa: BLE001 - errors can carry addresses and details
        _LOGGER.debug("Integration tool call failed: category=%s", type(err).__name__)
        return {"error": "tool_call_failed", "error_text": CALL_FAILED + warning}
    data = getattr(result, "data", result)
    if not isinstance(data, dict):
        data = {"result": data}
    # The top-level error key is the failure signal; a result field named
    # "error" on a success must not turn into one.
    if getattr(result, "error", False):
        data = {
            "error": "tool_error",
            **({} if binding.read_only else {"error_text": TOOL_FAILED}),
            "result": data,
        }
    elif "error" in data:
        data = {"result": data}
    return _bounded(data, "tool_error", CALL_FAILED + warning)
