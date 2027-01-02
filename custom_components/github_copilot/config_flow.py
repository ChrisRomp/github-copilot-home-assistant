"""Home Assistant configuration and options flows."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.const import CONF_LLM_HASS_API, CONF_PROMPT
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api_errors import is_quota_error
from .auth import (
    CredentialStore,
    OAuthError,
    ReauthenticationRequired,
    async_get_account_id,
    async_start_reauth_flow,
    poll_for_device_token,
    request_device_code,
    validate_pat,
)
from .const import (
    AUTH_METHOD_PAT,
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_ACCOUNT_ID,
    CONF_AI_TASK_MODEL,
    CONF_AI_TASK_MODEL_BILLING,
    CONF_AI_TASK_TIMEOUT,
    CONF_ALLOW_ALL_SATELLITES,
    CONF_ALLOWED_SATELLITES,
    CONF_AUTH_METHOD,
    CONF_DECISION_MODEL,
    CONF_ENABLE_DEVICE_CONTROL,
    CONF_ENABLE_HOME_ASSISTANT_API,
    CONF_ENABLE_SHARED_MEMORY,
    CONF_ENABLE_SPOOK_API,
    CONF_LLM_APIS,
    CONF_LLM_APIS_ALL,
    CONF_MCP_ALLOW_USERS,
    CONF_MCP_SATELLITES,
    CONF_MCP_SERVER_ENTRIES,
    CONF_MCP_SERVERS,
    CONF_MCP_WRITE_SERVERS,
    CONF_MODEL,
    CONF_MODEL_BILLING,
    CONF_REFRESH_TOKEN,
    CONF_REFRESH_TOKEN_EXPIRES_AT,
    DEFAULT_AI_TASK_TIMEOUT,
    DOMAIN,
    NAME,
    OAUTH_CLIENT_ID,
    OAUTH_DEVICE_VERIFICATION_URL,
    SPOOK_PLACEHOLDERS,
)
from .history import selected_satellite_entity_ids
from .llm_api import home_assistant_api_supported, saved_llm_apis
from .mcp_tools import (
    mcp_api_granted,
    mcp_entry_id,
    mcp_server_entries,
    registered_mcp_apis,
)
from .models import (
    find_fallback_model,
    model_billing,
    model_budget,
    model_label,
    selectable_models,
)
from .other_apis import registered_other_apis, selected_other_apis
from .runtime import async_probe_model_catalog, unpack_model_catalog
from .spook_tools import registered_spook_api

_LOGGER = logging.getLogger(__name__)
_AUTH_DATA_KEYS = (
    CONF_AUTH_METHOD,
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_REFRESH_TOKEN,
    CONF_REFRESH_TOKEN_EXPIRES_AT,
)


class GitHubCopilotConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up GitHub Copilot credentials and conversation options."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._device: dict[str, Any] | None = None
        self._credentials: dict[str, Any] = {}
        self._models: list[Any] = []
        self._decision_models: list[Any] = []
        self._reauth_entry: ConfigEntry | None = None
        self._oauth_task: asyncio.Task[dict[str, Any]] | None = None
        self._oauth_lock = asyncio.Lock()
        self._removed = False
        self._mcp_form_entries: dict[str, str] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Choose the GitHub sign-in method."""
        return self.async_show_menu(step_id="user", menu_options=["oauth", "pat"])

    async def async_step_oauth(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Sign in with GitHub's OAuth device authorization flow."""
        if not OAUTH_CLIENT_ID:
            return self.async_abort(reason="oauth_not_configured")

        async with self._oauth_lock:
            if self._removed:
                return self.async_abort(reason="oauth_failed")
            if self._oauth_task is None:
                session = async_get_clientsession(self.hass)
                try:
                    device = await request_device_code(session, OAUTH_CLIENT_ID)
                except OAuthError as err:
                    _LOGGER.warning("Unable to start GitHub OAuth device flow: %s", err)
                    return self.async_abort(reason="oauth_unavailable")
                if self._removed:
                    return self.async_abort(reason="oauth_failed")
                self._device = device
                self._oauth_task = self.hass.async_create_task(
                    poll_for_device_token(
                        session,
                        client_id=OAUTH_CLIENT_ID,
                        device_code=device["device_code"],
                        expires_in=int(device["expires_in"]),
                        interval=int(device.get("interval", 5)),
                    ),
                    "GitHub Copilot device authorization",
                )
            if self._oauth_task.done():
                return self.async_show_progress_done(next_step_id="oauth_complete")
            assert self._device is not None
            return self.async_show_progress(
                step_id="oauth",
                progress_action="authorize",
                progress_task=self._oauth_task,
                description_placeholders={
                    "verification_uri": self._device.get(
                        "verification_uri", OAUTH_DEVICE_VERIFICATION_URL
                    ),
                    "user_code": self._device["user_code"],
                },
            )

    async def async_step_oauth_complete(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Consume authorization only while the flow is still active."""
        if self._removed or self._oauth_task is None:
            return self.async_abort(reason="oauth_failed")
        if not self._oauth_task.done():
            return await self.async_step_oauth()
        try:
            self._credentials = self._oauth_task.result()
        except (OAuthError, asyncio.CancelledError) as err:
            _LOGGER.warning(
                "GitHub OAuth device flow did not complete (%s)", type(err).__name__
            )
            return self.async_abort(reason="oauth_failed")
        return await self._async_authentication_succeeded()

    @callback
    def async_remove(self) -> None:
        """Stop polling and discard secrets when HA closes the flow."""
        self._removed = True
        if self._oauth_task is not None:
            if not self._oauth_task.done():
                self._oauth_task.cancel()
            elif not self._oauth_task.cancelled():
                self._oauth_task.exception()
            self._oauth_task = None
        self._device = None
        self._credentials = {}
        super().async_remove()

    async def async_step_pat(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Set up using a fine-grained personal access token."""
        if user_input is not None:
            try:
                token = validate_pat(user_input["token"])
            except ValueError:
                return self.async_show_form(
                    step_id="pat",
                    data_schema=self._pat_schema(),
                    errors={"base": "invalid_pat"},
                )
            self._credentials = {
                CONF_AUTH_METHOD: AUTH_METHOD_PAT,
                CONF_ACCESS_TOKEN: token,
            }
            return await self._async_authentication_succeeded()

        return self.async_show_form(step_id="pat", data_schema=self._pat_schema())

    async def async_step_model(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Choose a Copilot model and optional conversation settings."""
        if self._removed:
            return self.async_abort(reason="oauth_failed")
        if user_input is not None:
            if errors := _form_errors(self.hass, user_input, self._mcp_form_entries):
                return self.async_show_form(
                    step_id="model",
                    data_schema=self._redisplay_schema(user_input),
                    errors=errors,
                    description_placeholders=SPOOK_PLACEHOLDERS,
                )
            self._credentials[CONF_MODEL_BILLING] = model_billing(
                user_input[CONF_MODEL], self._models
            )
            task_model = user_input.get(CONF_AI_TASK_MODEL, user_input[CONF_MODEL])
            self._credentials[CONF_AI_TASK_MODEL_BILLING] = model_billing(
                task_model, self._models
            )
            device_control_enabled = user_input[CONF_ENABLE_DEVICE_CONTROL]
            options = {
                CONF_MODEL: user_input[CONF_MODEL],
                CONF_AI_TASK_MODEL: task_model,
                CONF_AI_TASK_TIMEOUT: user_input.get(
                    CONF_AI_TASK_TIMEOUT, DEFAULT_AI_TASK_TIMEOUT
                ),
                CONF_ENABLE_DEVICE_CONTROL: device_control_enabled,
                CONF_ENABLE_SHARED_MEMORY: user_input.get(
                    CONF_ENABLE_SHARED_MEMORY, False
                ),
                CONF_PROMPT: user_input.get(CONF_PROMPT, ""),
                CONF_ALLOW_ALL_SATELLITES: user_input.get(
                    CONF_ALLOW_ALL_SATELLITES, False
                ),
                CONF_ALLOWED_SATELLITES: _satellite_registry_ids(
                    self.hass, user_input.get(CONF_ALLOWED_SATELLITES, [])
                ),
            }
            if CONF_DECISION_MODEL in user_input:
                options[CONF_DECISION_MODEL] = user_input[CONF_DECISION_MODEL]
            if CONF_ENABLE_HOME_ASSISTANT_API in user_input:
                options[CONF_ENABLE_HOME_ASSISTANT_API] = user_input[
                    CONF_ENABLE_HOME_ASSISTANT_API
                ]
            if user_input.get(CONF_ENABLE_SPOOK_API):
                options[CONF_ENABLE_SPOOK_API] = True
            _apply_mcp_options(self.hass, options, user_input, self._mcp_form_entries)
            _apply_other_api_options(options, user_input)
            options[CONF_LLM_HASS_API] = saved_llm_apis(options)
            return self.async_create_entry(
                title=NAME,
                data=self._credentials,
                options=options,
            )

        initial_values: dict[str, Any] = {}
        if self._decision_models:
            initial_values[CONF_DECISION_MODEL] = _default_decision_model_id(
                self._decision_models
            )
        return self.async_show_form(
            step_id="model",
            data_schema=self._form_schema(initial_values),
            description_placeholders=SPOOK_PLACEHOLDERS,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> dict[str, Any]:
        """Start reauthentication for an expired config entry."""
        entry_id = self.context.get("entry_id")
        self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id)
        if self._reauth_entry is None:
            return self.async_abort(reason="reauth_entry_missing")
        if not self._reauth_entry.data.get(CONF_ACCOUNT_ID):
            try:
                await CredentialStore(
                    self.hass, self._reauth_entry, OAUTH_CLIENT_ID
                ).async_ensure_account_id()
            except (OAuthError, ReauthenticationRequired):
                return self.async_abort(reason="account_identity_unknown")
        return self.async_show_menu(step_id="reauth", menu_options=["oauth", "pat"])

    async def _async_authentication_succeeded(self) -> dict[str, Any]:
        """Validate Copilot access and continue to model selection."""
        try:
            account_id = await async_get_account_id(
                async_get_clientsession(self.hass), self._credentials[CONF_ACCESS_TOKEN]
            )
            if self._removed:
                return self.async_abort(reason="oauth_failed")
            if (
                self._reauth_entry is not None
                and self._reauth_entry.data.get(CONF_ACCOUNT_ID) != account_id
            ):
                return self.async_abort(reason="account_mismatch")
            self._credentials[CONF_ACCOUNT_ID] = account_id
            catalog = unpack_model_catalog(
                await async_probe_model_catalog(
                    self._credentials[CONF_ACCESS_TOKEN],
                    flow_id=uuid.uuid4().hex,
                    hass=self.hass,
                )
            )
            self._models = selectable_models(catalog.models, auto=catalog.auto)
            self._decision_models = list(catalog.decision_models or [])
        except (OAuthError, ReauthenticationRequired):
            return self.async_abort(reason="cannot_connect")
        except (OSError, RuntimeError) as err:
            if is_quota_error(err):
                return self.async_abort(reason="quota_exceeded")
            _LOGGER.warning(
                "Unable to validate GitHub credentials or list Copilot models"
            )
            return self.async_abort(reason="cannot_connect")

        if self._removed:
            return self.async_abort(reason="oauth_failed")
        if not self._models:
            return self.async_abort(reason="no_models")
        if self._reauth_entry is not None:
            data = dict(self._reauth_entry.data)
            for key in _AUTH_DATA_KEYS:
                data.pop(key, None)
            return self.async_update_reload_and_abort(
                self._reauth_entry,
                data={**data, **self._credentials},
                reason="reauth_successful",
            )
        return await self.async_step_model()

    def _form_schema(self, values: Mapping[str, Any]) -> vol.Schema:
        """Build the form and remember the MCP entries it represents."""
        self._mcp_form_entries = _mcp_form_entries(self.hass, values)
        return _options_schema(
            self._model_options(),
            values,
            self.hass,
            decision_model_options=_decision_model_options(self._decision_models),
        )

    def _redisplay_schema(self, user_input: Mapping[str, Any]) -> vol.Schema:
        """Show submitted values again, judged against the form's own entries."""
        return self._form_schema(
            {**user_input, CONF_MCP_SERVER_ENTRIES: self._mcp_form_entries}
        )

    def _model_options(self) -> list[SelectOptionDict]:
        """Convert SDK model records to Home Assistant selector options."""
        return [
            SelectOptionDict(
                label=_model_label(model),
                value=model.id,
            )
            for model in self._models
        ]

    @staticmethod
    def _pat_schema() -> vol.Schema:
        """Return a password-masked fine-grained PAT field."""
        return vol.Schema(
            {
                vol.Required("token"): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.PASSWORD,
                        autocomplete="off",
                    )
                )
            }
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Create the options flow."""
        return GitHubCopilotOptionsFlow(config_entry)


class GitHubCopilotOptionsFlow(OptionsFlow):
    """Manage models, instructions, and Home Assistant tool access."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._entry = config_entry
        self._models: list[Any] = []
        self._decision_models: list[Any] = []
        self._mcp_form_entries: dict[str, str] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Show editable integration options."""
        if user_input is not None:
            options = dict(user_input)
            if errors := _form_errors(
                self.hass, options, self._mcp_form_entries, self._entry.options
            ):
                return self.async_show_form(
                    step_id="init",
                    data_schema=self._redisplay_schema(options),
                    errors=errors,
                    description_placeholders=SPOOK_PLACEHOLDERS,
                )
            options.setdefault(
                CONF_AI_TASK_MODEL,
                self._entry.options.get(CONF_AI_TASK_MODEL, options[CONF_MODEL]),
            )
            if not self._decision_models and CONF_DECISION_MODEL in self._entry.options:
                options.setdefault(
                    CONF_DECISION_MODEL, self._entry.options[CONF_DECISION_MODEL]
                )
            options.setdefault(CONF_AI_TASK_TIMEOUT, DEFAULT_AI_TASK_TIMEOUT)
            options.setdefault(CONF_ENABLE_SHARED_MEMORY, False)
            if not options.get(CONF_ENABLE_SPOOK_API):
                options.pop(CONF_ENABLE_SPOOK_API, None)
            options[CONF_ALLOW_ALL_SATELLITES] = bool(
                options.get(CONF_ALLOW_ALL_SATELLITES, False)
            )
            options[CONF_ALLOWED_SATELLITES] = _satellite_registry_ids(
                self.hass, options.get(CONF_ALLOWED_SATELLITES, [])
            )
            device_control_enabled = options[CONF_ENABLE_DEVICE_CONTROL]
            options[CONF_ENABLE_DEVICE_CONTROL] = device_control_enabled
            _apply_mcp_options(
                self.hass, options, dict(options), self._mcp_form_entries
            )
            _apply_other_api_options(options, dict(options))
            options[CONF_LLM_HASS_API] = saved_llm_apis(options)
            selected_model = options[CONF_MODEL]
            billing = model_billing(selected_model, self._models)
            saved_billing = self._entry.data.get(CONF_MODEL_BILLING, {})
            if (
                selected_model == self._entry.options.get(CONF_MODEL)
                and billing["multiplier"] is None
                and model_budget(selected_model, saved_billing) is not None
            ):
                billing = saved_billing
            self.hass.config_entries.async_update_entry(
                self._entry,
                data={
                    **self._entry.data,
                    CONF_MODEL_BILLING: billing,
                    CONF_AI_TASK_MODEL_BILLING: _billing_snapshot(
                        options[CONF_AI_TASK_MODEL],
                        self._models,
                        self._entry.data.get(CONF_AI_TASK_MODEL_BILLING, {}),
                    ),
                },
            )
            return self.async_create_entry(title="", data=options)

        try:
            models, auto, decision_models = await self._async_list_model_catalog()
            self._models = selectable_models(models, auto=auto)
            self._decision_models = list(decision_models)
        except ReauthenticationRequired:
            await async_start_reauth_flow(self.hass, self._entry)
            return self.async_abort(reason="reauth_required")
        except OAuthError:
            return self.async_abort(reason="cannot_connect")
        except (OSError, RuntimeError) as err:
            if is_quota_error(err):
                return self.async_abort(reason="quota_exceeded")
            _LOGGER.warning("Unable to load Copilot models for options")
            return self.async_abort(reason="cannot_connect")

        if not self._models:
            return self.async_abort(reason="no_models")

        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        saved_model = self._entry.options.get(CONF_MODEL)
        model_ids = [model.id for model in self._models]
        if saved_model in model_ids:
            default_model = saved_model
        elif saved_model and (
            fallback := find_fallback_model(
                saved_model,
                self._models,
                max_multiplier=model_budget(
                    saved_model, self._entry.data.get(CONF_MODEL_BILLING, {})
                ),
            )
        ):
            default_model = fallback
            errors["base"] = "model_unavailable_fallback"
            placeholders = {"model": saved_model, "fallback": fallback}
        else:
            default_model = model_ids[0]
            if saved_model:
                errors["base"] = "model_unavailable"
                placeholders = {"model": saved_model}

        task_model = self._entry.options.get(CONF_AI_TASK_MODEL, saved_model)
        task_default = task_model
        if task_model not in model_ids:
            task_default = (
                find_fallback_model(
                    task_model,
                    self._models,
                    max_multiplier=model_budget(
                        task_model, self._entry.data.get(CONF_AI_TASK_MODEL_BILLING, {})
                    ),
                )
                if task_model
                else None
            )
            task_default = task_default or model_ids[0]
            errors[CONF_AI_TASK_MODEL] = "task_model_unavailable"

        form_values = {
            **self._entry.options,
            CONF_MODEL: default_model,
            CONF_AI_TASK_MODEL: task_default,
        }
        if self._decision_models:
            decision_ids = [model.id for model in self._decision_models]
            saved_decision = self._entry.options.get(CONF_DECISION_MODEL)
            form_values[CONF_DECISION_MODEL] = (
                saved_decision
                if saved_decision in decision_ids
                else _default_decision_model_id(self._decision_models)
            )
        else:
            form_values.pop(CONF_DECISION_MODEL, None)

        return self.async_show_form(
            step_id="init",
            errors=errors,
            description_placeholders={**SPOOK_PLACEHOLDERS, **placeholders},
            data_schema=self._form_schema(form_values),
        )

    async def _async_list_model_catalog(
        self,
    ) -> tuple[list[Any], Any | None, list[Any]]:
        """Refresh chat, Auto/Fusion, and decision models via runtime or a probe."""
        runtime = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)
        if runtime is not None and runtime.is_started:
            models = await runtime.async_list_models(force_refresh=True)
            return (
                models,
                getattr(runtime, "auto_metadata", None),
                list(getattr(runtime, "decision_models", None) or []),
            )
        token = await CredentialStore(
            self.hass, self._entry, OAUTH_CLIENT_ID
        ).async_get_access_token()
        catalog = unpack_model_catalog(
            await async_probe_model_catalog(
                token, flow_id=uuid.uuid4().hex, hass=self.hass
            )
        )
        return catalog.models, catalog.auto, list(catalog.decision_models or [])

    def _form_schema(self, values: Mapping[str, Any]) -> vol.Schema:
        """Build the form and remember the MCP entries it represents."""
        self._mcp_form_entries = _mcp_form_entries(self.hass, values)
        return _options_schema(
            self._model_options(),
            values,
            self.hass,
            decision_model_options=_decision_model_options(self._decision_models),
        )

    def _redisplay_schema(self, user_input: Mapping[str, Any]) -> vol.Schema:
        """Show submitted values again, judged against the form's own entries."""
        return self._form_schema(
            {**user_input, CONF_MCP_SERVER_ENTRIES: self._mcp_form_entries}
        )

    def _model_options(self) -> list[SelectOptionDict]:
        """Convert SDK models to HA selector options."""
        return [
            SelectOptionDict(label=_model_label(model), value=model.id)
            for model in self._models
        ]


def _options_schema(
    model_options: list[SelectOptionDict],
    options: Mapping[str, Any],
    hass: Any,
    *,
    decision_model_options: list[SelectOptionDict] | None = None,
) -> vol.Schema:
    """Build the conversation settings form for setup and later changes."""
    selected_satellites = selected_satellite_entity_ids(
        hass, list(options.get(CONF_ALLOWED_SATELLITES, []))
    )
    satellite_field_options = (
        {"description": {"suggested_value": selected_satellites}}
        if selected_satellites
        else {"default": []}
    )
    fields: dict[Any, Any] = {
        vol.Required(
            CONF_MODEL, default=options.get(CONF_MODEL, vol.UNDEFINED)
        ): SelectSelector(
            SelectSelectorConfig(options=model_options, custom_value=False)
        ),
        vol.Optional(
            CONF_AI_TASK_MODEL,
            **(
                {"default": options[CONF_AI_TASK_MODEL]}
                if CONF_AI_TASK_MODEL in options
                else {}
            ),
        ): SelectSelector(
            SelectSelectorConfig(options=model_options, custom_value=False)
        ),
    }
    if decision_model_options:
        fields[
            vol.Optional(
                CONF_DECISION_MODEL,
                **(
                    {"default": options[CONF_DECISION_MODEL]}
                    if CONF_DECISION_MODEL in options
                    else {}
                ),
            )
        ] = SelectSelector(
            SelectSelectorConfig(options=decision_model_options, custom_value=False)
        )
    fields.update(
        {
            vol.Required(
                CONF_AI_TASK_TIMEOUT,
                default=options.get(CONF_AI_TASK_TIMEOUT, DEFAULT_AI_TASK_TIMEOUT),
            ): vol.All(vol.Coerce(int), vol.Range(min=1)),
            vol.Required(
                CONF_ENABLE_DEVICE_CONTROL,
                default=bool(
                    options.get(
                        CONF_ENABLE_DEVICE_CONTROL, options.get(CONF_LLM_HASS_API)
                    )
                ),
            ): BooleanSelector(),
            vol.Required(
                CONF_ALLOW_ALL_SATELLITES,
                default=bool(options.get(CONF_ALLOW_ALL_SATELLITES, False)),
            ): BooleanSelector(),
            vol.Optional(
                CONF_ALLOWED_SATELLITES,
                **satellite_field_options,
            ): EntitySelector(
                EntitySelectorConfig(domain="assist_satellite", multiple=True)
            ),
            vol.Required(
                CONF_ENABLE_SHARED_MEMORY,
                default=bool(options.get(CONF_ENABLE_SHARED_MEMORY, False)),
            ): BooleanSelector(),
        }
    )
    if home_assistant_api_supported() or options.get(CONF_ENABLE_HOME_ASSISTANT_API):
        fields[
            vol.Required(
                CONF_ENABLE_HOME_ASSISTANT_API,
                default=bool(options.get(CONF_ENABLE_HOME_ASSISTANT_API, False)),
            )
        ] = BooleanSelector()
    spook_shown = registered_spook_api(hass) is not None or bool(
        options.get(CONF_ENABLE_SPOOK_API)
    )
    if spook_shown:
        fields[
            vol.Required(
                CONF_ENABLE_SPOOK_API,
                default=bool(options.get(CONF_ENABLE_SPOOK_API, False)),
            )
        ] = BooleanSelector()
    other_options = _other_api_options(hass, options)
    if other_options or options.get(CONF_LLM_APIS_ALL):
        fields[
            vol.Required(
                CONF_LLM_APIS_ALL,
                default=bool(options.get(CONF_LLM_APIS_ALL, False)),
            )
        ] = BooleanSelector()
    if other_options:
        fields[
            vol.Optional(
                CONF_LLM_APIS,
                description={"suggested_value": selected_other_apis(options)},
            )
        ] = SelectSelector(
            SelectSelectorConfig(
                options=other_options, multiple=True, custom_value=False
            )
        )
    mcp_options = _mcp_server_options(hass, options)
    if mcp_options:
        apis = registered_mcp_apis(hass)
        for key in (CONF_MCP_SERVERS, CONF_MCP_WRITE_SERVERS):
            # A server replaced by a new MCP entry must be selected again.
            saved = [
                server
                for server in options.get(key) or []
                if server not in apis or mcp_api_granted(apis[server], options)
            ]
            fields[
                vol.Optional(
                    key,
                    description={"suggested_value": saved},
                )
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=mcp_options, multiple=True, custom_value=False
                )
            )
        fields[
            vol.Required(
                CONF_MCP_ALLOW_USERS,
                default=bool(options.get(CONF_MCP_ALLOW_USERS, False)),
            )
        ] = BooleanSelector()
    if mcp_options or spook_shown:
        mcp_satellites = selected_satellite_entity_ids(
            hass, list(options.get(CONF_MCP_SATELLITES) or [])
        )
        fields[
            vol.Optional(
                CONF_MCP_SATELLITES,
                **(
                    {"description": {"suggested_value": mcp_satellites}}
                    if mcp_satellites
                    else {"default": []}
                ),
            )
        ] = EntitySelector(
            EntitySelectorConfig(domain="assist_satellite", multiple=True)
        )
    fields[
        vol.Optional(
            CONF_PROMPT,
            description={"suggested_value": options.get(CONF_PROMPT, "")},
        )
    ] = TextSelector(TextSelectorConfig(multiline=True))
    return vol.Schema(fields)


def _other_api_options(hass: Any, options: Mapping[str, Any]) -> list[SelectOptionDict]:
    """List tool sets from other integrations, plus saved ones not loaded now."""
    apis = registered_other_apis(hass)
    choices = [
        SelectOptionDict(
            label=f"{api.name} (administrators only)"
            if getattr(api, "requires_admin", False)
            else api.name,
            value=api_id,
        )
        for api_id, api in sorted(apis.items(), key=lambda item: item[1].name)
    ]
    choices.extend(
        SelectOptionDict(label=f"{api_id} (unavailable)", value=api_id)
        for api_id in sorted(set(selected_other_apis(options)) - apis.keys())
    )
    return choices


def _apply_other_api_options(
    options: dict[str, Any], user_input: Mapping[str, Any]
) -> None:
    """Store only what is turned on, as the MCP options do."""
    selected = selected_other_apis(user_input)
    include_all = bool(user_input.get(CONF_LLM_APIS_ALL))
    options.pop(CONF_LLM_APIS, None)
    options.pop(CONF_LLM_APIS_ALL, None)
    if selected:
        options[CONF_LLM_APIS] = selected
    if include_all:
        options[CONF_LLM_APIS_ALL] = True


def _mcp_server_options(
    hass: Any, options: Mapping[str, Any]
) -> list[SelectOptionDict]:
    """List registered MCP servers, plus saved ones that are not loaded now."""
    apis = registered_mcp_apis(hass)
    choices = [
        SelectOptionDict(label=api.name, value=api_id)
        for api_id, api in sorted(apis.items(), key=lambda item: item[1].name)
    ]
    saved = {
        server
        for key in (CONF_MCP_SERVERS, CONF_MCP_WRITE_SERVERS)
        for server in options.get(key) or []
        if isinstance(server, str)
    }
    choices.extend(
        SelectOptionDict(label=f"{server} (unavailable)", value=server)
        for server in sorted(saved - apis.keys())
    )
    return choices


def _mcp_form_entries(hass: Any, values: Mapping[str, Any]) -> dict[str, str]:
    """Map each server choice in a form to the MCP entry it stands for.

    A loaded server stands for its current entry; one that is not loaded keeps
    the entry it was saved with.
    """
    apis = registered_mcp_apis(hass)
    saved = mcp_server_entries(values)
    entries = {}
    for choice in _mcp_server_options(hass, values):
        server = choice["value"]
        entry_id = mcp_entry_id(apis[server]) if server in apis else saved.get(server)
        if entry_id is not None:
            entries[server] = entry_id
    return entries


def _form_errors(
    hass: Any,
    user_input: Mapping[str, Any],
    form_entries: Mapping[str, str],
    saved: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Report every submit problem at once, so none is hidden by another."""
    errors = {}
    if (
        user_input.get(CONF_ENABLE_HOME_ASSISTANT_API)
        and not home_assistant_api_supported()
    ):
        errors[CONF_ENABLE_HOME_ASSISTANT_API] = "home_assistant_api_unavailable"
    if (
        user_input.get(CONF_ENABLE_SPOOK_API)
        and not (saved or {}).get(CONF_ENABLE_SPOOK_API)
        and registered_spook_api(hass) is None
    ):
        errors[CONF_ENABLE_SPOOK_API] = "spook_unavailable"
    if _mcp_servers_changed(hass, user_input, form_entries):
        errors["base"] = "mcp_server_changed"
    return errors


def _mcp_servers_changed(
    hass: Any, user_input: Mapping[str, Any], form_entries: Mapping[str, str]
) -> bool:
    """Detect a selected server whose MCP entry changed after the form opened."""
    apis = registered_mcp_apis(hass)
    return any(
        server in apis and mcp_entry_id(apis[server]) != form_entries.get(server)
        for server in user_input.get(CONF_MCP_SERVERS) or []
        if isinstance(server, str)
    )


def _apply_mcp_options(
    hass: Any,
    options: dict[str, Any],
    user_input: Mapping[str, Any],
    form_entries: Mapping[str, str],
) -> None:
    """Store non-empty selections bound to the MCP entries the form showed.

    Write grants need a selected server. A server that is not loaded keeps the
    entry the form showed for it, so a temporary unload keeps its grants.
    """
    servers = [
        server
        for server in user_input.get(CONF_MCP_SERVERS) or []
        if isinstance(server, str)
    ]
    writable = [
        server
        for server in user_input.get(CONF_MCP_WRITE_SERVERS) or []
        if server in servers
    ]
    apis = registered_mcp_apis(hass)
    entries = {}
    for server in servers:
        entry_id = (
            mcp_entry_id(apis[server]) if server in apis else form_entries.get(server)
        )
        if entry_id is not None:
            entries[server] = entry_id
    allow_users = bool(user_input.get(CONF_MCP_ALLOW_USERS, False))
    satellites = _satellite_registry_ids(hass, user_input.get(CONF_MCP_SATELLITES, []))
    for key in (
        CONF_MCP_SERVERS,
        CONF_MCP_WRITE_SERVERS,
        CONF_MCP_SERVER_ENTRIES,
        CONF_MCP_ALLOW_USERS,
        CONF_MCP_SATELLITES,
    ):
        options.pop(key, None)
    if servers:
        options[CONF_MCP_SERVERS] = servers
    if writable:
        options[CONF_MCP_WRITE_SERVERS] = writable
    if entries:
        options[CONF_MCP_SERVER_ENTRIES] = entries
    if servers and allow_users:
        options[CONF_MCP_ALLOW_USERS] = True
    # Spook's tools use the same satellite list, and need no MCP server.
    if (servers or user_input.get(CONF_ENABLE_SPOOK_API)) and satellites:
        options[CONF_MCP_SATELLITES] = satellites


def _satellite_registry_ids(hass: Any, entity_ids: Any) -> list[str]:
    """Persist stable registry IDs, never renameable satellite entity IDs."""
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    if not isinstance(entity_ids, (list, tuple)):
        return []
    if not entity_ids:
        return []
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    return sorted(
        {
            entry.id
            for entity_id in entity_ids
            if isinstance(entity_id, str)
            and (entry := registry.async_get(entity_id)) is not None
            and entry.domain == "assist_satellite"
        }
    )


def _model_label(model: Any) -> str:
    """Show known billing alongside the account's model choices."""
    return model_label(model)


def _decision_model_options(models: list[Any]) -> list[SelectOptionDict]:
    """Convert SDK decision model records to Home Assistant selector options."""
    return [
        SelectOptionDict(
            label=getattr(model, "name", None) or model.id,
            value=model.id,
        )
        for model in models
    ]


def _default_decision_model_id(models: list[Any]) -> str:
    """Return the default decision model ID, falling back to the first entry."""
    for model in models:
        if getattr(model, "is_default", False):
            return model.id
    return models[0].id


def _billing_snapshot(
    model: str, models: list[Any], previous: dict[str, Any]
) -> dict[str, Any]:
    """Keep known billing only when it describes the unchanged model."""
    billing = model_billing(model, models)
    if billing["multiplier"] is None and model_budget(model, previous) is not None:
        return dict(previous)
    return billing
