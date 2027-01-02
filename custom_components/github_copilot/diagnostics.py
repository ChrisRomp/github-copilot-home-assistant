"""Diagnostics for the GitHub Copilot integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .const import (
    CONF_DECISION_MODEL,
    CONF_ENABLE_SHARED_MEMORY,
    CONF_ENABLE_SPOOK_API,
    CONF_LLM_APIS_ALL,
    DOMAIN,
    IMAGE_GENERATION_VERIFIED,
    IMAGE_HOST_BUDGET_VERIFIED,
    IMAGE_INPUT_VERIFIED,
)
from .models import has_auto_model
from .other_apis import registered_other_apis, selected_other_apis
from .spook_tools import registered_spook_api

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .runtime import CopilotRuntime


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, object]:
    """Return diagnostics without credentials or conversation content."""
    runtime: CopilotRuntime | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    images = getattr(runtime, "image_models", None)
    image_model = next((model for model in images or [] if model.is_default), None)
    availability = getattr(image_model, "availability", None)
    configured_decision_model = entry.options.get(CONF_DECISION_MODEL)
    decision_model = (
        runtime.decision_model(configured_decision_model)
        if runtime is not None and callable(getattr(runtime, "decision_model", None))
        else None
    )
    return {
        "auth_method": entry.data.get("auth_method"),
        "has_access_token": bool(entry.data.get("access_token")),
        "selected_model": entry.options.get("model"),
        "active_model": (
            runtime.backend.active_model
            if runtime is not None and runtime.backend is not None
            else None
        ),
        "ai_task_model": entry.options.get("ai_task_model", entry.options.get("model")),
        "active_ai_task_model": (
            getattr(runtime.backend, "active_task_model", None)
            if runtime is not None and runtime.backend is not None
            else None
        ),
        "ai_task_timeout": entry.options.get("ai_task_timeout", 180),
        "auto_model_available": has_auto_model(
            getattr(runtime, "_models", None) or (),
            auto=getattr(runtime, "auto_metadata", None),
        ),
        "image_input_verified": IMAGE_INPUT_VERIFIED,
        "image_generation_verified": IMAGE_GENERATION_VERIFIED,
        "image_host_budget_verified": IMAGE_HOST_BUDGET_VERIFIED,
        "native_image_model": getattr(image_model, "id", None),
        "native_image_model_availability": getattr(availability, "value", availability),
        "decision_model": configured_decision_model,
        "native_decision_model": getattr(decision_model, "id", None),
        "device_control_enabled": entry.options.get("enable_device_control", False),
        "home_assistant_api_enabled": entry.options.get(
            "enable_home_assistant_api", False
        ),
        "spook_api_enabled": entry.options.get(CONF_ENABLE_SPOOK_API, False),
        "spook_api_registered": registered_spook_api(hass) is not None,
        # Counts only: an integration may put user text in an API ID or name.
        "other_apis_all_enabled": entry.options.get(CONF_LLM_APIS_ALL, False),
        "other_apis_selected": len(selected_other_apis(entry.options)),
        "other_apis_registered": len(registered_other_apis(hass)),
        "runtime_started": runtime is not None and runtime.is_started,
        "shared_memory_enabled": entry.options.get(CONF_ENABLE_SHARED_MEMORY, False),
        "shared_memory_count": getattr(getattr(runtime, "memory", None), "count", None),
    }
