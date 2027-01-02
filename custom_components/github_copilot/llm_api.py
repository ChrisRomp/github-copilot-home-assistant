"""Select Home Assistant LLM APIs and enforce their caller requirements."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from .const import (
    CONF_ENABLE_DEVICE_CONTROL,
    CONF_ENABLE_HOME_ASSISTANT_API,
    CONF_ENABLE_SPOOK_API,
    TOOL_SET_LOAD_TIMEOUT_SECONDS,
)

if TYPE_CHECKING:
    from homeassistant.core import Context, HomeAssistant

ASSIST_API = "assist"
HOME_ASSISTANT_API = "homeassistant"
SPOOK_API = "spook"
ADMIN_REQUIRED = "No Home Assistant user is linked to this request."
ADMIN_REQUIRED_DIAGNOSTIC = (
    "No Home Assistant user is linked to this request. Use an administrator "
    "account or disable administrator tools in the GitHub Copilot integration "
    "settings."
)
ADMIN_USER_REQUIRED = (
    "The Home Assistant user for this request is not an administrator."
)
ADMIN_USER_REQUIRED_DIAGNOSTIC = (
    "The Home Assistant user for this request is not an administrator. Use an "
    "administrator account or disable administrator tools in the GitHub Copilot "
    "integration settings."
)
API_UNAVAILABLE = (
    "Home Assistant administrator tools are unavailable on this Home Assistant version."
)
API_UNAVAILABLE_DIAGNOSTIC = (
    "Home Assistant administrator tools require Home Assistant 2026.11 or newer."
)


def admin_notice_for_diagnostics(notice: str | None) -> str | None:
    """Keep task diagnostics actionable without lengthening voice replies."""
    return {
        ADMIN_REQUIRED: ADMIN_REQUIRED_DIAGNOSTIC,
        ADMIN_USER_REQUIRED: ADMIN_USER_REQUIRED_DIAGNOSTIC,
        API_UNAVAILABLE: API_UNAVAILABLE_DIAGNOSTIC,
    }.get(notice, notice)


def home_assistant_api_supported() -> bool:
    """Detect the API in the running HA version, including compatible backports."""
    return getattr(llm, "LLM_API_HOME_ASSISTANT", None) == HOME_ASSISTANT_API


def selected_llm_apis(options: Mapping[str, Any]) -> list[str] | None:
    """Return the configured APIs that exist in the running HA version."""
    apis = [ASSIST_API] if options.get(CONF_ENABLE_DEVICE_CONTROL) else []
    if options.get(CONF_ENABLE_HOME_ASSISTANT_API) and home_assistant_api_supported():
        apis.append(HOME_ASSISTANT_API)
    return apis or None


def saved_llm_apis(options: Mapping[str, Any]) -> list[str] | None:
    """Return the APIs to record in `llm_hass_api`, which Spook reads.

    Spook's repair looks for assistants with Home Assistant's API selected and
    not Spook's. Spook's tools are not requested through Home Assistant's
    merged API at runtime: that API refuses callers who are not administrators.
    """
    apis = selected_llm_apis(options) or []
    if options.get(CONF_ENABLE_SPOOK_API):
        apis.append(SPOOK_API)
    return apis or None


def api_includes(api_instance: Any, api_id: str) -> bool:
    """Check whether an API instance includes one of its constituent APIs."""
    api = getattr(api_instance, "api", None)
    if api is None:
        return False
    merged_apis = getattr(api, "llm_apis", None)
    if merged_apis is not None:
        return any(
            getattr(merged_api, "id", None) == api_id for merged_api in merged_apis
        )
    return getattr(api, "id", None) == api_id


async def async_admin_only_tools(
    hass: HomeAssistant, api_instance: Any, llm_context: Any
) -> set[str]:
    """Name the tools that only Home Assistant's administrator API provides.

    HA's merged API does not record which API a tool came from, so compare it
    with Assist's own tools. Assist's tools stay loaded; these can be searched.
    """
    if not api_includes(api_instance, HOME_ASSISTANT_API):
        return set()
    names = {tool.name for tool in api_instance.tools}
    if not api_includes(api_instance, ASSIST_API):
        return names
    try:
        async with asyncio.timeout(TOOL_SET_LOAD_TIMEOUT_SECONDS):
            assist = await llm.async_get_api(hass, ASSIST_API, llm_context)
    except Exception:  # noqa: BLE001 - this only decides what may load on demand
        # Without the comparison, every tool stays loaded.
        return set()
    # HA prefixes a tool with its API's ID when both APIs have a different one.
    return names - {
        name for tool in assist.tools for name in (tool.name, f"assist__{tool.name}")
    }


async def async_is_admin(hass: HomeAssistant, context: Context | None) -> bool:
    """Check the current request's user, not the integration owner's account."""
    user_id = context.user_id if context is not None else None
    user = await hass.auth.async_get_user(user_id) if user_id else None
    return user is not None and user.is_admin


async def async_available_llm_apis(
    hass: HomeAssistant, options: Mapping[str, Any], context: Context | None
) -> tuple[list[str] | None, str | None]:
    """Keep normal tools available while explaining unavailable administrator tools."""
    apis = selected_llm_apis(options) or []
    if options.get(CONF_ENABLE_HOME_ASSISTANT_API):
        if not home_assistant_api_supported():
            return apis or None, API_UNAVAILABLE
        user_id = context.user_id if context is not None else None
        user = await hass.auth.async_get_user(user_id) if user_id else None
        if user is None or not user.is_admin:
            apis.remove(HOME_ASSISTANT_API)
            return (
                apis or None,
                ADMIN_USER_REQUIRED if user is not None else ADMIN_REQUIRED,
            )
    return apis or None, None


async def async_require_admin(hass: HomeAssistant, context: Context | None) -> None:
    """Recheck authorization before every administrator-capable tool invocation."""
    user_id = context.user_id if context is not None else None
    user = await hass.auth.async_get_user(user_id) if user_id else None
    if user is None:
        raise HomeAssistantError(ADMIN_REQUIRED)
    if not user.is_admin:
        raise HomeAssistantError(ADMIN_USER_REQUIRED)
