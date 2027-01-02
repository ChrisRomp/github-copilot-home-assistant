"""Offer Spook's tools to Copilot with the access rules Spook itself enforces.

Spook registers its own LLM API marked administrator-only, so Home Assistant
refuses it for any request without an administrator. Like the MCP tools, Spook
is therefore used through its own API instance, and this module decides who gets
which tools. Spook refuses again on every call, so these rules never grant more
than Spook allows:

- Administrators get every tool Spook hands out. Spook's own settings (tools
  switched off, look only) decide that set.
- Signed-in users who are not administrators get nothing. Spook refuses all of
  its tools for them, so `mcp_allow_users` cannot grant it.
- Requests without a user from a satellite in `mcp_satellites` get only
  read-only tools that are not about people. Spook refuses the rest.
- AI Tasks without a user never get Spook's tools.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import probatio
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from .const import (
    CONF_ENABLE_SPOOK_API,
    CONF_MCP_SATELLITES,
    SPOOK_MAX_DESCRIPTION,
    SPOOK_MAX_INSPECTED,
    SPOOK_MAX_PROMPT,
    SPOOK_MAX_SCHEMA_BYTES,
    SPOOK_MAX_TOOLS,
    TOOL_SET_LOAD_TIMEOUT_SECONDS,
)
from .history import satellite_registry_id
from .mcp_tools import MAY_HAVE_COMPLETED, _bounded, mcp_tools_deferred
from .schema import convert_tool_schema

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

SPOOK_API_ID = "spook"
SPOOK_API_CLASS = "SpookAPI"
# Spook names its tools `spook__<name>`, which cannot clash with the integration's.
_SDK_NAME = re.compile(r"spook__[A-Za-z0-9_]{1,50}")
SPOOK_API_MODULE = "custom_components.spook"
SPOOK_FULL = "full"
SPOOK_LOOK_ONLY = "look_only"
CALLER_NOT_ALLOWED = "Spook tools are not available for this request."
SPOOK_DISABLED = "Spook tools are disabled for this agent."
SPOOK_UNAVAILABLE = "Spook is unavailable in Home Assistant."
SPOOK_CONTEXT_SOURCE = "spook_api"
PROMPT_TRUNCATED = (
    "\n[Incomplete: Spook's guidance was cut because it exceeds the integration's "
    "limit.]"
)
TOOL_NOT_ALLOWED = "This Spook tool is not available for this request."
CALL_FAILED = "The Spook tool could not complete this request."
INVALID_ARGUMENTS = "The arguments are not valid for this Spook tool."
WRITE_FAILED = "Spook reported an error." + MAY_HAVE_COMPLETED


@dataclass(frozen=True)
class SpookToolBinding:
    """One Spook tool as the SDK sees it."""

    sdk_name: str
    tool: Any
    description: str
    parameters: dict[str, Any]
    definition_bytes: int


@dataclass(frozen=True)
class SpookTools:
    """Spook's API instance and the tools this caller may use from it."""

    api: Any
    instance: Any
    bindings: list[SpookToolBinding]
    skipped: int = 0
    prompt: str = ""


def is_spook_api(api: Any) -> bool:
    """Trust the providing class, not an API ID that any integration can choose."""
    cls = type(api)
    return cls.__name__ == SPOOK_API_CLASS and (
        cls.__module__ == SPOOK_API_MODULE
        or cls.__module__.startswith(f"{SPOOK_API_MODULE}.")
    )


def registered_spook_api(hass: HomeAssistant) -> Any | None:
    """Return Spook's API when Spook is loaded and registered it."""
    get_apis = getattr(llm, "async_get_apis", None)
    if get_apis is None:
        return None
    return next(
        (api for api in get_apis(hass) if api.id == SPOOK_API_ID and is_spook_api(api)),
        None,
    )


async def async_spook_caller_status(
    hass: HomeAssistant,
    options: Mapping[str, Any],
    context: Any,
    *,
    satellite_id: str | None = None,
    is_task: bool = False,
) -> str:
    """Check caller access independently of Spook's temporary availability."""
    if not options.get(CONF_ENABLE_SPOOK_API):
        return "disabled"
    ha_context = getattr(context, "context", None)
    user_id = getattr(ha_context, "user_id", None)
    if user_id is not None:
        user = await hass.auth.async_get_user(user_id)
        if user is None or not getattr(user, "is_active", True):
            return "request_context_unavailable"
        return SPOOK_FULL if user.is_admin else "user_not_allowed"
    if is_task:
        return "task_without_user"
    if ha_context is None or not hasattr(ha_context, "user_id"):
        return "request_context_unavailable"
    registry_id = satellite_registry_id(hass, satellite_id)
    if registry_id is None:
        return "unrecognized_satellite"
    if registry_id not in set(options.get(CONF_MCP_SATELLITES) or ()):
        return "satellite_not_allowed"
    return SPOOK_LOOK_ONLY


def spook_tool_allowed(tool: Any, access: str) -> bool:
    """Apply the same read-only limit Spook enforces for requests without a user."""
    if access == SPOOK_FULL:
        return True
    annotations = getattr(tool, "annotations", None)
    return (
        access == SPOOK_LOOK_ONLY
        and bool(getattr(annotations, "read_only", False))
        and not getattr(tool, "about_people", False)
    )


def _binding(tool: Any, instance: Any) -> SpookToolBinding | None:
    """Convert one tool, or return None when the SDK could not take it."""
    name = str(tool.name)
    if not _SDK_NAME.fullmatch(name):
        return None
    try:
        parameters = convert_tool_schema(
            tool.parameters, custom_serializer=instance.custom_serializer
        )
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            return None
        schema_bytes = len(json.dumps(parameters, default=str).encode())
    except Exception:  # noqa: BLE001 - schemas and serializers run integration code
        return None
    description = str(tool.description or "")
    try:
        if len(description.encode("utf-8")) > SPOOK_MAX_DESCRIPTION:
            return None
    except UnicodeError:
        return None
    size = len(
        json.dumps(
            {"name": name, "description": description, "parameters": parameters},
            default=str,
        ).encode()
    )
    if schema_bytes > SPOOK_MAX_SCHEMA_BYTES:
        return None
    return SpookToolBinding(name, tool, description or name, parameters, size)


def spook_context_result(prompt: str) -> dict[str, str]:
    """Return the context-tool result for Spook's guidance."""
    return {"source": SPOOK_CONTEXT_SOURCE, "content": prompt}


def _bounded_prompt(text: str) -> str:
    """Fit the serialized context result in SPOOK_MAX_PROMPT bytes, and say so."""

    def size(content: str) -> int:
        return len(json.dumps(spook_context_result(content)).encode())

    if size(text) <= SPOOK_MAX_PROMPT:
        return text
    cut = len(text)
    while cut > 0:
        candidate = text[:cut] + PROMPT_TRUNCATED
        used = size(candidate)
        if used <= SPOOK_MAX_PROMPT:
            return candidate
        # Escaping can multiply the size, so shrink in proportion to the overflow.
        cut = min(cut - 1, cut * SPOOK_MAX_PROMPT // used - 8)
    return PROMPT_TRUNCATED


async def async_spook_tools(
    hass: HomeAssistant, llm_context: Any, access: str
) -> SpookTools | None:
    """Collect the caller's catalog, or None if the API is unavailable to them."""
    api = registered_spook_api(hass)
    if api is None or access not in (SPOOK_FULL, SPOOK_LOOK_ONLY):
        return None
    async with asyncio.timeout(TOOL_SET_LOAD_TIMEOUT_SECONDS):
        instance = await api.async_get_api_instance(llm_context)
    # HA dispatches by name to the first match, so a repeated name is ambiguous.
    counts = Counter(str(tool.name) for tool in instance.tools)
    bindings = []
    inspected = 0
    skipped = 0
    for tool in instance.tools:
        if not spook_tool_allowed(tool, access):
            continue
        # Bound the conversion work, and count what the model will not see.
        if (
            counts[str(tool.name)] > 1
            or len(bindings) >= SPOOK_MAX_TOOLS
            or inspected >= SPOOK_MAX_INSPECTED
        ):
            skipped += 1
            continue
        inspected += 1
        if binding := _binding(tool, instance):
            bindings.append(binding)
        else:
            skipped += 1
    if not bindings and not skipped:
        return SpookTools(api, instance, [])
    # The prompt names tools and carries the owner's instructions. It is written
    # for everything Spook hands an administrator, so only they get it.
    prompt = (
        _bounded_prompt(str(getattr(instance, "api_prompt", "") or ""))
        if access == SPOOK_FULL
        else ""
    )
    return SpookTools(api, instance, bindings, skipped, prompt)


def spook_request_notice(spook: SpookTools | None) -> str:
    """Report availability or skipped counts without including tool data."""
    if spook is None:
        return (
            "Home Assistant integration notice: Spook is unavailable for this "
            "request. No Spook tools are provided for this turn."
        )
    if not spook.skipped:
        return ""
    return (
        "Home Assistant integration notice: "
        f"{spook.skipped} Spook tool(s) were skipped because they are unsupported "
        "or exceed the integration's limits. If the request needs them, say so "
        "briefly, without technical details."
    )


async def async_call_spook_tool(
    hass: HomeAssistant,
    get_options: Callable[[], Mapping[str, Any]],
    spook: SpookTools,
    binding: SpookToolBinding,
    arguments: dict[str, Any],
    call_id: str,
    caller_access: Callable[[], Awaitable[str]],
    on_write: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Recheck the caller, the option and Spook's registration, then call the tool."""
    access = await caller_access()
    if access == "disabled":
        raise HomeAssistantError(SPOOK_DISABLED)
    if access not in (SPOOK_FULL, SPOOK_LOOK_ONLY):
        raise HomeAssistantError(CALLER_NOT_ALLOWED)
    if not get_options().get(CONF_ENABLE_SPOOK_API):
        raise HomeAssistantError(SPOOK_DISABLED)
    if registered_spook_api(hass) is not spook.api:
        raise HomeAssistantError(SPOOK_UNAVAILABLE)
    if binding not in spook.bindings or not spook_tool_allowed(binding.tool, access):
        raise HomeAssistantError(TOOL_NOT_ALLOWED)
    read_only = bool(
        getattr(getattr(binding.tool, "annotations", None), "read_only", False)
    )
    if on_write is not None and not read_only:
        on_write()
    try:
        result = await spook.instance.async_call_tool(
            llm.ToolInput(
                tool_name=binding.tool.name,
                tool_args=arguments,
                id=call_id,
                external=True,
            )
        )
    except Exception as err:  # noqa: BLE001 - Spook errors can carry paths and details
        _LOGGER.debug("Spook tool call failed: category=%s", type(err).__name__)
        if isinstance(err, (vol.Invalid, probatio.Invalid)):
            return {
                "error": "spook_invalid_arguments",
                "error_text": INVALID_ARGUMENTS
                + ("" if read_only else MAY_HAVE_COMPLETED),
            }
        # A write may have been applied before the call failed.
        return {
            "error": "spook_call_failed",
            "error_text": CALL_FAILED + ("" if read_only else MAY_HAVE_COMPLETED),
        }
    data = getattr(result, "data", result)
    if not isinstance(data, dict):
        data = {"result": data}
    # The top-level error key is the failure signal; a result field named
    # "error" on a success must not turn into one.
    if getattr(result, "error", False):
        # A failed write may have been partly or fully applied.
        data = {
            "error": "spook_tool_error",
            **({} if read_only else {"error_text": WRITE_FAILED}),
            "result": data,
        }
    elif "error" in data:
        data = {"result": data}
    # An unserializable result may still follow a write that took effect.
    return _bounded(
        data,
        "spook_tool_error",
        CALL_FAILED + ("" if read_only else MAY_HAVE_COMPLETED),
    )


def spook_tools_deferred(spook: SpookTools) -> bool:
    """Defer a large tool set; Spook has hundreds, so the model searches them."""
    return mcp_tools_deferred(spook.bindings)
