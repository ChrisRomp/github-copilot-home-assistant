"""Tests for the Copilot runtime's credential-provider boundary."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from copilot._jsonrpc import JsonRpcError
from copilot.client import GitHubTokenProviderArgs
from copilot.rpc import GitHubTokenAcquireReason
from homeassistant.core import HomeAssistant

from custom_components.github_copilot.auth import OAuthError, ReauthenticationRequired
from custom_components.github_copilot.memory import MemoryManager
from custom_components.github_copilot.runtime import CopilotRuntime


@pytest.fixture
def oauth_runtime(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 10000)
    runtime = CopilotRuntime.__new__(CopilotRuntime)
    runtime.entry = SimpleNamespace(data={"access_token_expires_at": 10000 + 28800})
    runtime.credentials = SimpleNamespace(
        async_get_access_token=AsyncMock(return_value="oauth_access_token")
    )
    return runtime


@pytest.mark.parametrize(
    "host", ["github.com", "https://github.com", "https://github.com/"]
)
@pytest.mark.parametrize("reason", list(GitHubTokenAcquireReason))
async def test_token_provider_accepts_sdk_github_com_host(oauth_runtime, host, reason):
    result = await oauth_runtime.async_github_token_provider(
        GitHubTokenProviderArgs(host=host, session_id="session", reason=reason)
    )
    assert result == {
        "kind": "token",
        "accessToken": "oauth_access_token",
        "expiresIn": 28800,
    }


@pytest.mark.parametrize(
    "host",
    [
        "example.com",
        "https://github.com.attacker.invalid",
        "https://github.com@attacker.invalid",
        "http://github.com",
        "https://github.com:8443",
        "https://github.com/path",
        "",
    ],
)
async def test_token_provider_refuses_other_authorities_without_reading_credentials(
    oauth_runtime, host, caplog
):
    result = await oauth_runtime.async_github_token_provider(
        GitHubTokenProviderArgs(
            host=host, session_id=None, reason=GitHubTokenAcquireReason.INITIAL
        )
    )
    assert result == {"kind": "cancelled"}
    oauth_runtime.credentials.async_get_access_token.assert_not_awaited()
    assert "Refusing credentials" in caplog.text


@pytest.mark.parametrize("seconds_remaining", [-1, 0, 60, 3600, 3601])
async def test_token_provider_enforces_sdk_minimum_remaining_lifetime(
    oauth_runtime, seconds_remaining
):
    oauth_runtime.entry.data["access_token_expires_at"] = 10000 + seconds_remaining
    request = GitHubTokenProviderArgs(
        host="https://github.com",
        session_id=None,
        reason=GitHubTokenAcquireReason.REFRESH,
    )
    if seconds_remaining <= 3600:
        with pytest.raises(OAuthError, match="expires too soon"):
            await oauth_runtime.async_github_token_provider(request)
    else:
        result = await oauth_runtime.async_github_token_provider(request)
        assert result["expiresIn"] == seconds_remaining


async def test_token_provider_does_not_invent_oauth_expiry(oauth_runtime):
    oauth_runtime.entry.data.clear()
    with pytest.raises(ReauthenticationRequired, match="no token expiry"):
        await oauth_runtime.async_github_token_provider(
            GitHubTokenProviderArgs(
                host="https://github.com",
                session_id=None,
                reason=GitHubTokenAcquireReason.INITIAL,
            )
        )


def _runtime_for_models() -> CopilotRuntime:
    import asyncio

    runtime = CopilotRuntime.__new__(CopilotRuntime)
    runtime.entry = SimpleNamespace(
        entry_id="entry", data={}, options={"model": "model-1"}
    )
    runtime.hass = SimpleNamespace(data={}, verify_event_loop_thread=Mock())
    runtime.image_models = None
    runtime.decision_models = None
    runtime.backend = None
    runtime._models = None
    runtime._models_fetched_at = 0.0
    runtime._models_lock = asyncio.Lock()

    async def get_access_token() -> str:
        return "token"

    runtime.credentials = SimpleNamespace(async_get_access_token=get_access_token)
    return runtime


@pytest.mark.parametrize(
    ("available", "default", "operations", "expected"),
    [
        ("available", True, ["generate", "edit"], True),
        ("unavailable", True, ["generate"], False),
        ("available", False, ["generate"], False),
        ("available", True, ["edit"], False),
    ],
)
def test_image_model_requires_authorized_default_generate_operation(
    available, default, operations, expected
):
    runtime = _runtime_for_models()
    model = SimpleNamespace(
        id="native-image",
        availability=available,
        is_default=default,
        supported_operations=operations,
    )
    runtime.image_models = [model]
    assert (runtime.image_model() is model) is expected


def test_image_model_is_disabled_for_unverified_runtime(monkeypatch):
    from copilot import _cli_version

    runtime = _runtime_for_models()
    runtime.image_models = [
        SimpleNamespace(
            id="native-image",
            availability="available",
            is_default=True,
            supported_operations=["generate"],
        )
    ]
    monkeypatch.setattr(_cli_version, "CLI_VERSION", "unverified")
    assert runtime.image_model() is None


def test_decision_model_prefers_selected_then_default_then_first():
    runtime = _runtime_for_models()
    assert runtime.decision_model() is None
    runtime.decision_models = []
    assert runtime.decision_model() is None

    first = SimpleNamespace(id="decision-a", is_default=False)
    second = SimpleNamespace(id="decision-b", is_default=True)
    runtime.decision_models = [first, second]
    assert runtime.decision_model() is second
    assert runtime.decision_model("decision-a") is first
    assert runtime.decision_model("missing") is second

    runtime.decision_models = [first]
    assert runtime.decision_model() is first


async def test_fallback_probe_recovers_decision_catalog_and_clears_stale_models(
    sdk_runtime, monkeypatch
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    runtime.credentials.async_get_access_token = AsyncMock(return_value="token")
    runtime._async_list_models_rpc = AsyncMock(
        side_effect=RuntimeError("Running client discovery failed")
    )
    decision = SimpleNamespace(id="decision-default", is_default=True)
    runtime.decision_models = [SimpleNamespace(id="stale-decision", is_default=True)]
    sdk_runtime.client.rpc = SimpleNamespace(
        models=SimpleNamespace(
            list=AsyncMock(
                return_value=SimpleNamespace(
                    models=[SimpleNamespace(id="model")],
                    image_models=None,
                    decision_models=[decision],
                )
            )
        )
    )
    notified = Mock()
    monkeypatch.setattr(sdk_runtime.module, "async_dispatcher_send", notified)
    await runtime.async_list_models()
    assert runtime.decision_models == [decision]
    assert runtime.decision_model() is decision
    notified.assert_called_once()
    await runtime.async_stop()


@pytest.mark.asyncio
async def test_model_list_is_cached_until_forced() -> None:
    runtime = _runtime_for_models()
    calls = 0

    async def list_rpc(token: str) -> list[SimpleNamespace]:
        nonlocal calls
        calls += 1
        return [SimpleNamespace(id=f"model-{calls}")]

    runtime._async_list_models_rpc = list_rpc

    assert [m.id for m in await runtime.async_list_models()] == ["model-1"]
    assert [m.id for m in await runtime.async_list_models()] == ["model-1"]
    forced = await runtime.async_list_models(force_refresh=True)
    assert [m.id for m in forced] == ["model-2"]
    assert calls == 2


@pytest.mark.asyncio
async def test_model_list_falls_back_to_temporary_client(monkeypatch) -> None:
    from custom_components.github_copilot import runtime as runtime_module

    runtime = _runtime_for_models()

    async def failing_rpc(token: str) -> list[SimpleNamespace]:
        raise RuntimeError("experimental RPC unavailable")

    async def probe(token: str, *, flow_id: str, hass):
        assert token == "token"
        return [SimpleNamespace(id="probed-model")], None, None

    runtime._async_list_models_rpc = failing_rpc
    monkeypatch.setattr(runtime_module, "async_probe_model_catalog", probe)

    models = await runtime.async_list_models()
    assert [model.id for model in models] == ["probed-model"]


@pytest.mark.asyncio
async def test_model_discovery_quota_is_reported_without_temporary_client_retry(
    monkeypatch,
) -> None:
    from unittest.mock import AsyncMock, Mock

    from custom_components.github_copilot import runtime as runtime_module

    runtime = _runtime_for_models()
    runtime.backend = SimpleNamespace(report_quota_exceeded=Mock())
    runtime._async_list_models_rpc = AsyncMock(
        side_effect=RuntimeError("Quota exceeded")
    )
    probe = AsyncMock()
    monkeypatch.setattr(runtime_module, "async_probe_model_catalog", probe)
    with pytest.raises(RuntimeError, match="quota exceeded"):
        await runtime.async_list_models()
    runtime.backend.report_quota_exceeded.assert_called_once()
    probe.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("HTTP 401 Unauthorized"),
        JsonRpcError(-32603, "Request rejected", data={"statusCode": 401}),
        JsonRpcError(
            -32603, "Request rejected", data={"error": {"code": "invalid_token"}}
        ),
    ],
)
async def test_running_discovery_rejected_pat_requires_reauth_without_retry(
    monkeypatch, error
):
    from custom_components.github_copilot import runtime as runtime_module

    runtime = _runtime_for_models()
    runtime.entry.data = {"auth_method": "pat", "access_token": "revoked-pat"}
    runtime._async_list_models_rpc = AsyncMock(side_effect=error)
    probe = AsyncMock()
    monkeypatch.setattr(runtime_module, "async_probe_model_catalog", probe)
    with pytest.raises(ReauthenticationRequired):
        await runtime.async_list_models()
    probe.assert_not_awaited()
    assert runtime._models is None
    assert runtime.entry.options["model"] == "model-1"


@pytest.fixture
def sdk_runtime(ha_boundary, monkeypatch):
    import copilot

    module = ha_boundary.load("runtime")
    hass = SimpleNamespace(
        data={},
        is_stopping=False,
        verify_event_loop_thread=Mock(),
        config_entries=SimpleNamespace(async_schedule_reload=Mock()),
        config=SimpleNamespace(path=Mock(return_value=str(Path.cwd()))),
        bus=SimpleNamespace(async_listen_once=Mock(return_value=Mock())),
    )
    monkeypatch.setattr(
        sys.modules["homeassistant.const"],
        "EVENT_HOMEASSISTANT_STOP",
        "homeassistant_stop",
        raising=False,
    )
    entry = SimpleNamespace(
        entry_id="entry",
        data={},
        options={},
        async_create_background_task=Mock(
            side_effect=lambda hass, coro, name: asyncio.create_task(coro, name=name)
        ),
    )
    runtime = module.CopilotRuntime(hass, entry)
    runtime.base_directory = Mock()
    runtime.credentials.async_ensure_account_id = AsyncMock(return_value="123")
    client = SimpleNamespace(
        start=AsyncMock(),
        stop=AsyncMock(),
        force_stop=AsyncMock(),
        rpc=SimpleNamespace(
            models=SimpleNamespace(
                list=AsyncMock(
                    return_value=SimpleNamespace(
                        models=[SimpleNamespace(id="model")], image_models=None
                    )
                )
            )
        ),
    )
    factory = Mock(return_value=client)
    monkeypatch.setattr(copilot, "CopilotClient", factory)
    monkeypatch.setattr(
        module, "async_runtime_path", AsyncMock(return_value="/unused-runtime")
    )
    cleanup = SimpleNamespace(
        async_run=AsyncMock(), stop=Mock(), async_close=AsyncMock()
    )
    cleanup_factory = Mock(return_value=cleanup)
    monkeypatch.setattr(module, "SessionCleanup", cleanup_factory)
    backend = SimpleNamespace(
        async_stop=AsyncMock(),
        mark_runtime_stopped=Mock(),
        is_session_protected=Mock(return_value=False),
    )
    backend_factory = Mock(return_value=backend)
    monkeypatch.setitem(
        sys.modules,
        "custom_components.github_copilot.backend",
        SimpleNamespace(ConversationBackend=backend_factory),
    )
    directory = SimpleNamespace(name=str(Path.cwd()), cleanup=Mock())
    monkeypatch.setattr(module.tempfile, "mkdtemp", Mock(return_value=directory.name))
    monkeypatch.setattr(module.shutil, "rmtree", directory.cleanup)
    return SimpleNamespace(
        module=module,
        runtime=runtime,
        client=client,
        factory=factory,
        backend=backend,
        backend_factory=backend_factory,
        startup_cleanup=cleanup.async_run,
        cleanup=cleanup,
        cleanup_factory=cleanup_factory,
        directory=directory,
    )


async def test_runtime_disables_native_expiry_so_backend_owns_session_lifetime(
    sdk_runtime,
):
    await sdk_runtime.runtime.async_start()
    assert (
        sdk_runtime.factory.call_args.kwargs["runtime"].session_idle_timeout_seconds
        == 0
    )
    assert sdk_runtime.runtime.is_started
    await sdk_runtime.runtime.async_stop()


@pytest.mark.parametrize("enabled", [False, True])
async def test_runtime_loads_memory_only_when_enabled_and_closes_before_backend(
    sdk_runtime, enabled
):
    runtime = sdk_runtime.runtime
    runtime.entry.options["enable_shared_memory"] = enabled

    async def load():
        sdk_runtime.factory.assert_not_called()
        return {"revision": 0, "facts": []}

    runtime.memory.async_snapshot = AsyncMock(side_effect=load)
    await runtime.async_start()
    assert runtime.memory.async_snapshot.await_count == int(enabled)
    assert sdk_runtime.backend_factory.call_args.kwargs["memory"] is runtime.memory
    assert (
        sdk_runtime.backend_factory.call_args.kwargs["usage_handler"]
        == runtime.usage.on_event
    )

    async def stop():
        assert runtime.memory._closed
        assert not runtime.memory._lock.locked()

    sdk_runtime.backend.async_stop.side_effect = stop
    await runtime.async_stop()


async def test_memory_load_failure_prevents_startup_without_overwriting(sdk_runtime):
    from custom_components.github_copilot.memory import MemoryStorageError

    runtime = sdk_runtime.runtime
    runtime.entry.options["enable_shared_memory"] = True
    runtime.memory.async_snapshot = AsyncMock(
        side_effect=MemoryStorageError("Memory is corrupt and preserved.")
    )
    with pytest.raises(MemoryStorageError, match="preserved"):
        await runtime.async_start()
    sdk_runtime.factory.assert_not_called()
    sdk_runtime.backend_factory.assert_not_called()
    await runtime.async_stop()


@pytest.mark.parametrize("availability", ["available", "unavailable", None])
async def test_fallback_probe_recovers_image_catalog_without_bypassing_gate(
    sdk_runtime, monkeypatch, availability
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    runtime.credentials.async_get_access_token = AsyncMock(return_value="token")
    runtime._async_list_models_rpc = AsyncMock(
        side_effect=RuntimeError("Running client discovery failed")
    )
    image = SimpleNamespace(
        id="native-image",
        is_default=True,
        availability=availability,
        supported_operations=["generate"],
    )
    images = [image] if availability is not None else None
    runtime.image_models = [
        SimpleNamespace(
            id="stale-image",
            is_default=True,
            availability="available",
            supported_operations=["generate"],
        )
    ]
    sdk_runtime.client.rpc = SimpleNamespace(
        models=SimpleNamespace(
            list=AsyncMock(
                return_value=SimpleNamespace(
                    models=[SimpleNamespace(id="model")], image_models=images
                )
            )
        )
    )
    notified = Mock()
    monkeypatch.setattr(sdk_runtime.module, "async_dispatcher_send", notified)
    models = await runtime.async_list_models()
    assert [model.id for model in models] == ["model"]
    assert runtime.image_models == images
    assert (runtime.image_model() is image) is (availability == "available")
    assert (
        sdk_runtime.client.rpc.models.list.await_args.args[0].git_hub_token == "token"
    )
    notified.assert_called_once()
    await runtime.async_list_models()
    assert runtime._async_list_models_rpc.await_count == 1
    assert (runtime.image_model() is image) is (availability == "available")
    await runtime.async_stop()


async def test_runtime_cleans_abandoned_sessions_before_admitting_requests(sdk_runtime):
    async def cleanup(phase, protected):
        sdk_runtime.client.start.assert_awaited_once()
        assert phase == "startup"
        assert not protected("anything")
        args = sdk_runtime.cleanup_factory.call_args.args
        assert args[0] is sdk_runtime.client
        assert args[1] is sdk_runtime.runtime.base_directory
        assert not sdk_runtime.runtime.is_started
        sdk_runtime.backend_factory.assert_not_called()

    sdk_runtime.startup_cleanup.side_effect = cleanup
    await sdk_runtime.runtime.async_start()
    sdk_runtime.startup_cleanup.assert_awaited_once()
    sdk_runtime.backend_factory.assert_called_once()
    assert sdk_runtime.runtime.is_started
    await sdk_runtime.runtime.async_stop()


async def test_cancelled_startup_cleanup_does_not_create_backend(sdk_runtime):
    sdk_runtime.startup_cleanup.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await sdk_runtime.runtime.async_start()
    sdk_runtime.backend_factory.assert_not_called()
    assert not sdk_runtime.runtime.is_started
    await sdk_runtime.runtime.async_stop()
    sdk_runtime.client.stop.assert_awaited_once()


@pytest.mark.parametrize("failed_stage", ["start", "model_catalog"])
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RuntimeError("HTTP 401 Unauthorized"), ReauthenticationRequired),
        (
            JsonRpcError(
                -32603, "Request rejected", data={"error": {"code": "bad_credentials"}}
            ),
            ReauthenticationRequired,
        ),
        (RuntimeError("HTTP 403 Forbidden: model policy"), RuntimeError),
        (RuntimeError("HTTP 429 Too many requests"), RuntimeError),
        (RuntimeError("Quota exceeded"), RuntimeError),
        (RuntimeError("Model not available"), RuntimeError),
    ],
)
async def test_probe_classifies_only_confirmed_auth_rejections_and_cleans_up(
    sdk_runtime, failed_stage, error, expected
):
    failing_call = (
        sdk_runtime.client.start
        if failed_stage == "start"
        else sdk_runtime.client.rpc.models.list
    )
    failing_call.side_effect = error
    with pytest.raises(expected):
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=sdk_runtime.runtime.hass
        )
    sdk_runtime.client.stop.assert_awaited_once()
    sdk_runtime.directory.cleanup.assert_called_once()


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_probe_force_stops_before_deleting_directory(sdk_runtime, error_type):
    error = error_type("graceful stop failed")
    sdk_runtime.client.stop.side_effect = error
    forced = False

    async def force_stop():
        nonlocal forced
        sdk_runtime.directory.cleanup.assert_not_called()
        forced = True

    def remove_directory(directory):
        assert forced
        assert directory == Path(sdk_runtime.directory.name)

    sdk_runtime.client.force_stop.side_effect = force_stop
    sdk_runtime.directory.cleanup.side_effect = remove_directory
    with pytest.raises(error_type) as raised:
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=sdk_runtime.runtime.hass
        )
    assert raised.value is error
    sdk_runtime.client.force_stop.assert_awaited_once()
    sdk_runtime.directory.cleanup.assert_called_once()
    assert sdk_runtime.module._DATA_PROBE_CLEANUP not in sdk_runtime.runtime.hass.data


async def test_cancelling_probe_during_stop_waits_for_force_stop(sdk_runtime):
    stopping, forcing, forced = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stop():
        stopping.set()
        await asyncio.Event().wait()

    async def force_stop():
        forcing.set()
        await forced.wait()

    sdk_runtime.client.stop.side_effect = stop
    sdk_runtime.client.force_stop.side_effect = force_stop
    task = asyncio.create_task(
        sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=sdk_runtime.runtime.hass
        )
    )
    await stopping.wait()
    task.cancel()
    await forcing.wait()
    assert not task.done()
    sdk_runtime.directory.cleanup.assert_not_called()
    forced.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    sdk_runtime.directory.cleanup.assert_called_once()


@pytest.mark.parametrize("error_type", [OSError, asyncio.CancelledError])
async def test_probe_retains_client_and_directory_if_force_stop_fails(
    sdk_runtime, error_type, caplog
):
    sdk_runtime.client.stop.side_effect = RuntimeError("graceful stop failed")
    force_error = error_type("process still running")
    sdk_runtime.client.force_stop.side_effect = force_error
    hass = sdk_runtime.runtime.hass

    with pytest.raises(error_type) as raised:
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=hass
        )
    assert raised.value is force_error
    sdk_runtime.directory.cleanup.assert_not_called()
    pending = list(hass.data[sdk_runtime.module._DATA_PROBE_CLEANUP].values())
    assert len(pending) == 1
    assert pending[0].client is sdk_runtime.client
    assert pending[0].directory == Path(sdk_runtime.directory.name)
    assert "Failed to force-stop a Copilot model probe" in caplog.text
    assert "retaining its client and directory" in caplog.text
    hass.bus.async_listen_once.assert_called_once()

    sdk_runtime.client.stop.side_effect = None
    listener = hass.bus.async_listen_once.call_args.args[1]
    await listener(SimpleNamespace())
    assert sdk_runtime.module._DATA_PROBE_CLEANUP not in hass.data
    assert pending[0].client is pending[0].directory is None
    sdk_runtime.directory.cleanup.assert_called_once()
    hass.bus.async_listen_once.return_value.assert_called_once_with()


@pytest.mark.parametrize(
    "original_error",
    [ReauthenticationRequired("sign in again"), asyncio.CancelledError()],
)
@pytest.mark.parametrize("force_fails", [False, True])
async def test_probe_cleanup_does_not_replace_original_error(
    sdk_runtime, original_error, force_fails, caplog
):
    sdk_runtime.client.rpc.models.list.side_effect = original_error
    sdk_runtime.client.stop.side_effect = RuntimeError("graceful stop failed")
    if force_fails:
        sdk_runtime.client.force_stop.side_effect = OSError("process still running")

    with pytest.raises(type(original_error)) as raised:
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=sdk_runtime.runtime.hass
        )
    assert raised.value is original_error
    sdk_runtime.client.force_stop.assert_awaited_once()
    assert "Copilot model probe cleanup reported an error" in caplog.text
    if force_fails:
        sdk_runtime.directory.cleanup.assert_not_called()
        sdk_runtime.client.stop.side_effect = None
        listener = sdk_runtime.runtime.hass.bus.async_listen_once.call_args.args[1]
        await listener(SimpleNamespace())
    else:
        sdk_runtime.directory.cleanup.assert_called_once()


async def test_next_probe_retries_failed_cleanup_before_creating_client(sdk_runtime):
    hass = sdk_runtime.runtime.hass
    sdk_runtime.client.stop.side_effect = RuntimeError("graceful stop failed")
    sdk_runtime.client.force_stop.side_effect = OSError("process still running")
    with pytest.raises(OSError):
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="first", hass=hass
        )

    with pytest.raises(OSError):
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="second", hass=hass
        )
    sdk_runtime.factory.assert_called_once()
    sdk_runtime.directory.cleanup.assert_not_called()

    sdk_runtime.client.stop.side_effect = None
    models = await sdk_runtime.module.async_probe_models(
        "test-pat", flow_id="third", hass=hass
    )
    assert [model.id for model in models] == ["model"]
    assert sdk_runtime.factory.call_count == 2
    assert sdk_runtime.directory.cleanup.call_count == 2
    assert sdk_runtime.module._DATA_PROBE_CLEANUP not in hass.data


async def test_probe_retains_failed_directory_cleanup_without_stopping_again(
    sdk_runtime,
):
    hass = sdk_runtime.runtime.hass
    sdk_runtime.directory.cleanup.side_effect = OSError("directory is locked")
    with pytest.raises(OSError, match="directory is locked"):
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=hass
        )
    pending = next(iter(hass.data[sdk_runtime.module._DATA_PROBE_CLEANUP].values()))
    assert pending.client is None
    sdk_runtime.directory.cleanup.side_effect = None
    await pending.async_stop()
    sdk_runtime.client.stop.assert_awaited_once()
    sdk_runtime.client.force_stop.assert_not_awaited()
    assert sdk_runtime.module._DATA_PROBE_CLEANUP not in hass.data


async def test_cancelled_directory_cleanup_is_retained_and_not_started_twice(
    sdk_runtime,
):
    entered, finish = threading.Event(), threading.Event()

    def remove_directory(directory):
        entered.set()
        assert finish.wait(timeout=5)

    sdk_runtime.directory.cleanup.side_effect = remove_directory
    hass = sdk_runtime.runtime.hass
    task = asyncio.create_task(
        sdk_runtime.module.async_probe_models("test-pat", flow_id="flow", hass=hass)
    )
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        pending = next(iter(hass.data[sdk_runtime.module._DATA_PROBE_CLEANUP].values()))
        assert pending.client is None
        assert not pending._directory_cleanup.done()
        retry = asyncio.create_task(pending.async_stop())
        await asyncio.sleep(0)
        assert not retry.done()
    finally:
        finish.set()
    await retry
    sdk_runtime.directory.cleanup.assert_called_once()
    sdk_runtime.client.stop.assert_awaited_once()
    assert sdk_runtime.module._DATA_PROBE_CLEANUP not in hass.data


async def test_probe_preserves_stop_cancellation_when_force_stop_fails(sdk_runtime):
    error = asyncio.CancelledError()
    sdk_runtime.client.stop.side_effect = error
    sdk_runtime.client.force_stop.side_effect = OSError("process still running")
    hass = sdk_runtime.runtime.hass
    with pytest.raises(asyncio.CancelledError) as raised:
        await sdk_runtime.module.async_probe_models(
            "test-pat", flow_id="flow", hass=hass
        )
    assert raised.value is error
    sdk_runtime.directory.cleanup.assert_not_called()
    pending = next(iter(hass.data[sdk_runtime.module._DATA_PROBE_CLEANUP].values()))
    assert pending.client is sdk_runtime.client
    sdk_runtime.client.stop.side_effect = None
    await pending.async_stop()


async def test_runtime_stop_drains_backend_before_stopping_client_and_is_idempotent(
    sdk_runtime,
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def stop_backend():
        entered.set()
        await finish.wait()

    sdk_runtime.backend.async_stop.side_effect = stop_backend
    first = asyncio.create_task(runtime.async_stop())
    await entered.wait()
    second = asyncio.create_task(runtime.async_stop())
    await asyncio.sleep(0)
    assert not second.done()
    sdk_runtime.client.stop.assert_not_awaited()
    finish.set()
    await asyncio.gather(first, second)
    await runtime.async_stop()
    sdk_runtime.backend.async_stop.assert_awaited_once()
    sdk_runtime.client.stop.assert_awaited_once()
    assert runtime.backend is runtime.client is None
    assert not runtime.is_started


@pytest.mark.parametrize("failed_stage", ["backend", "client"])
async def test_runtime_stop_clears_references_even_if_cleanup_fails(
    sdk_runtime, failed_stage
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    if failed_stage == "backend":
        sdk_runtime.backend.async_stop.side_effect = RuntimeError("Cleanup failed")
    else:
        sdk_runtime.client.stop.side_effect = RuntimeError("Cleanup failed")
    with pytest.raises(RuntimeError, match="Cleanup failed"):
        await runtime.async_stop()
    await runtime.async_stop()
    sdk_runtime.backend.async_stop.assert_awaited_once()
    sdk_runtime.client.stop.assert_awaited_once()
    if failed_stage == "client":
        sdk_runtime.client.force_stop.assert_awaited_once()
    else:
        sdk_runtime.client.force_stop.assert_not_awaited()
    assert runtime.backend is runtime.client is None
    assert not runtime.is_started


async def test_runtime_stop_retains_client_for_retry_if_force_stop_also_fails(
    sdk_runtime,
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    sdk_runtime.client.stop.side_effect = RuntimeError("Cleanup failed")
    sdk_runtime.client.force_stop.side_effect = OSError("Process could not exit")
    with pytest.raises(OSError, match="Process could not exit"):
        await runtime.async_stop()
    assert runtime.client is sdk_runtime.client
    sdk_runtime.client.stop.side_effect = None
    await runtime.async_stop()
    assert runtime.client is None
    assert sdk_runtime.backend.async_stop.await_count == 2
    assert sdk_runtime.client.stop.await_count == 2


@pytest.mark.parametrize("force_fails", [False, True])
async def test_stop_cancellation_finalizes_only_confirmed_native_exit(
    sdk_runtime, force_fails
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    image_guard = asyncio.Lock()
    await image_guard.acquire()
    sdk_runtime.backend.mark_runtime_stopped.side_effect = image_guard.release
    entered, finish = asyncio.Event(), asyncio.Event()
    sdk_runtime.client.stop.side_effect = RuntimeError("Graceful stop failed")

    async def force_stop():
        entered.set()
        await finish.wait()
        if force_fails:
            raise OSError("Native termination failed")

    sdk_runtime.client.force_stop.side_effect = force_stop
    caller = asyncio.create_task(runtime.async_stop())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        caller.cancel()
        await asyncio.sleep(0)
        caller.cancel()
        await asyncio.sleep(0)
        assert not caller.done()
        assert image_guard.locked()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        if force_fails:
            assert runtime.client is sdk_runtime.client
            assert runtime.backend is sdk_runtime.backend
            sdk_runtime.backend.mark_runtime_stopped.assert_not_called()
            assert image_guard.locked()
        else:
            assert runtime.client is runtime.backend is None
            sdk_runtime.backend.mark_runtime_stopped.assert_called_once()
            assert not image_guard.locked()
    finally:
        finish.set()
        await asyncio.gather(caller, return_exceptions=True)
        sdk_runtime.client.stop.side_effect = None
        sdk_runtime.client.force_stop.side_effect = None
        await runtime.async_stop()


async def test_runtime_graceful_stop_timeout_forces_exit(sdk_runtime, monkeypatch):
    monkeypatch.setattr(sdk_runtime.module, "SDK_CLEANUP_TIMEOUT_SECONDS", 0.01)
    await sdk_runtime.runtime.async_start()

    async def wedged():
        await asyncio.Event().wait()

    sdk_runtime.client.stop.side_effect = wedged
    await asyncio.wait_for(sdk_runtime.runtime.async_stop(), timeout=1)
    sdk_runtime.client.force_stop.assert_awaited_once()
    assert sdk_runtime.runtime.client is None
    sdk_runtime.backend.mark_runtime_stopped.assert_called_once()


async def test_failed_force_stop_has_a_bound_and_retains_runtime_for_retry(
    sdk_runtime, monkeypatch
):
    monkeypatch.setattr(sdk_runtime.module, "SDK_CLEANUP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(sdk_runtime.module, "SDK_FORCE_STOP_TIMEOUT_SECONDS", 0.01)
    await sdk_runtime.runtime.async_start()

    async def wedged():
        await asyncio.Event().wait()

    sdk_runtime.client.stop.side_effect = wedged
    sdk_runtime.client.force_stop.side_effect = wedged
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(sdk_runtime.runtime.async_stop(), timeout=1)
    assert sdk_runtime.runtime.client is sdk_runtime.client
    assert sdk_runtime.runtime.backend is sdk_runtime.backend
    sdk_runtime.backend.mark_runtime_stopped.assert_not_called()
    sdk_runtime.client.stop.side_effect = None
    sdk_runtime.client.force_stop.side_effect = None
    await sdk_runtime.runtime.async_stop()
    sdk_runtime.backend.mark_runtime_stopped.assert_called_once()


async def test_runtime_unload_can_reap_a_wedged_backend_without_stop_lock_deadlock(
    sdk_runtime, ha_boundary, monkeypatch
):
    from custom_components.github_copilot.const import DATA_IMAGE_LOCK, DOMAIN

    module = ha_boundary.load("backend")
    constructor = sys.modules[
        "custom_components.github_copilot.backend"
    ].ConversationBackend
    constructor.side_effect = module.ConversationBackend
    monkeypatch.setattr(module, "SDK_CLEANUP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(
        sys.modules["homeassistant.components.conversation"],
        "AssistantContent",
        SimpleNamespace,
        raising=False,
    )
    entered = asyncio.Event()

    async def execute(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    async def abort():
        await asyncio.Event().wait()

    session = SimpleNamespace(
        session_id="image-session",
        on=Mock(return_value=Mock()),
        abort=AsyncMock(side_effect=abort),
        disconnect=AsyncMock(),
        rpc=SimpleNamespace(
            tools=SimpleNamespace(execute=AsyncMock(side_effect=execute))
        ),
    )
    sdk_runtime.client.create_session = AsyncMock(return_value=session)
    sdk_runtime.client.delete_session = AsyncMock()
    runtime = sdk_runtime.runtime
    runtime.credentials.async_get_access_token = AsyncMock(return_value="token")
    runtime.async_list_models = AsyncMock(return_value=[])
    runtime.hass.data[DOMAIN] = {"entry": runtime}
    await runtime.async_start()
    runtime.image_models = [
        SimpleNamespace(
            id="image",
            availability="available",
            is_default=True,
            supported_operations=["generate"],
        )
    ]
    caller = asyncio.create_task(
        runtime.backend.async_generate_image(
            "image",
            module.ImageTaskRequest(text="Draw", context=SimpleNamespace()),
            SimpleNamespace(conversation_id="image"),
        )
    )
    await entered.wait()
    await asyncio.wait_for(runtime.async_stop(), timeout=1)
    with pytest.raises(ha_boundary.HomeAssistantError, match="shutting down"):
        await caller
    sdk_runtime.client.force_stop.assert_awaited_once()
    sdk_runtime.client.delete_session.assert_awaited_once_with("image-session")
    assert runtime.backend is runtime.client is None
    assert not runtime.hass.data[DATA_IMAGE_LOCK].locked()
    runtime.hass.config_entries.async_schedule_reload.assert_not_called()


async def test_concurrent_force_stop_is_single_flight(sdk_runtime):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    await asyncio.gather(
        runtime._async_force_stop_client(sdk_runtime.client),
        runtime._async_force_stop_client(sdk_runtime.client),
    )
    sdk_runtime.client.force_stop.assert_awaited_once()
    await runtime.async_stop()


async def test_recovery_marks_unavailable_and_schedules_reload_without_awaiting_turns(
    sdk_runtime,
):
    from custom_components.github_copilot.const import DOMAIN

    runtime = sdk_runtime.runtime
    await runtime.async_start()
    runtime.hass.data[DOMAIN] = {runtime.entry.entry_id: runtime}
    constructor = sys.modules[
        "custom_components.github_copilot.backend"
    ].ConversationBackend
    callback = constructor.call_args.kwargs["on_runtime_failure"]
    callback(True)
    assert not runtime.is_started
    assert runtime.image_models is None
    runtime.hass.config_entries.async_schedule_reload.assert_called_once_with("entry")
    runtime.hass.config_entries.async_schedule_reload.reset_mock()
    runtime._stopping = True
    callback(True)
    runtime.hass.config_entries.async_schedule_reload.assert_not_called()
    await runtime.async_stop()


async def test_runtime_stop_force_stops_client_if_graceful_stop_is_cancelled(
    sdk_runtime,
):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    sdk_runtime.client.stop.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await runtime.async_stop()
    sdk_runtime.client.force_stop.assert_awaited_once()
    assert runtime.client is None
    await runtime.async_stop()
    sdk_runtime.client.stop.assert_awaited_once()


async def test_daily_maintenance_waits_after_startup_and_after_each_pass(
    sdk_runtime, monkeypatch
):
    intervals, ticks = asyncio.Queue(), asyncio.Queue()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def sleep(seconds):
        intervals.put_nowait(seconds)
        await ticks.get()

    async def run(phase, protected):
        if phase == "periodic":
            assert protected is sdk_runtime.backend.is_session_protected
            entered.set()
            await finish.wait()

    monkeypatch.setattr(sdk_runtime.module.asyncio, "sleep", sleep)
    sdk_runtime.cleanup.async_run.side_effect = run
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    task = runtime._maintenance_task
    try:
        assert await asyncio.wait_for(intervals.get(), 1) == 24 * 60 * 60
        assert sdk_runtime.cleanup.async_run.await_count == 1
        ticks.put_nowait(None)
        await asyncio.wait_for(entered.wait(), 1)
        assert intervals.empty()
        assert sdk_runtime.cleanup.async_run.await_count == 2
        finish.set()
        assert await asyncio.wait_for(intervals.get(), 1) == 24 * 60 * 60
        assert sdk_runtime.cleanup.async_run.await_count == 2
        await runtime.async_stop()
        assert task.done()
        sdk_runtime.cleanup.stop.assert_called()
        sdk_runtime.cleanup.async_close.assert_awaited_once()
        await runtime.async_stop()
        sdk_runtime.cleanup.async_close.assert_awaited_once()
    finally:
        finish.set()
        await runtime.async_stop()


@pytest.mark.parametrize("reason", ["failed", "stopping", "replacement", "ha_stop"])
async def test_daily_worker_does_not_run_on_stopped_or_replaced_runtime(
    sdk_runtime, monkeypatch, reason
):
    sleeping, tick = asyncio.Event(), asyncio.Event()

    async def sleep(seconds):
        sleeping.set()
        await tick.wait()

    monkeypatch.setattr(sdk_runtime.module.asyncio, "sleep", sleep)
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    task = runtime._maintenance_task
    await asyncio.wait_for(sleeping.wait(), 1)
    if reason == "failed":
        runtime.is_started = False
    elif reason == "stopping":
        runtime._stopping = True
    elif reason == "replacement":
        runtime.client = object()
    else:
        runtime.hass.is_stopping = True
    tick.set()
    await asyncio.wait_for(task, 1)
    assert sdk_runtime.cleanup.async_run.await_count == 1
    runtime.client = sdk_runtime.client
    await runtime.async_stop()


async def test_stop_cancels_daily_pass_before_backend_and_closes_after_native_stop(
    sdk_runtime, monkeypatch
):
    sleeping, tick = asyncio.Event(), asyncio.Event()
    entered, interrupted = asyncio.Event(), asyncio.Event()
    order = []

    async def sleep(seconds):
        sleeping.set()
        await tick.wait()

    async def run(phase, protected):
        if phase == "periodic":
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                order.append("maintenance")
                interrupted.set()

    async def stop_backend():
        assert interrupted.is_set()
        order.append("backend")

    async def stop_client():
        order.append("native")

    async def close():
        order.append("cursor")

    monkeypatch.setattr(sdk_runtime.module.asyncio, "sleep", sleep)
    sdk_runtime.cleanup.async_run.side_effect = run
    sdk_runtime.cleanup.async_close.side_effect = close
    sdk_runtime.backend.async_stop.side_effect = stop_backend
    sdk_runtime.client.stop.side_effect = stop_client
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    await asyncio.wait_for(sleeping.wait(), 1)
    tick.set()
    await asyncio.wait_for(entered.wait(), 1)
    await runtime.async_stop()
    assert order == ["maintenance", "backend", "native", "cursor"]


async def test_cancelled_stop_still_tears_down_after_maintenance_quiesces(
    sdk_runtime, monkeypatch
):
    entered, finish = asyncio.Event(), asyncio.Event()
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    original = runtime._async_quiesce_maintenance

    async def quiesce():
        entered.set()
        await finish.wait()
        await original()

    monkeypatch.setattr(runtime, "_async_quiesce_maintenance", quiesce)
    stopping = asyncio.create_task(runtime.async_stop())
    await asyncio.wait_for(entered.wait(), 1)
    stopping.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    sdk_runtime.backend.async_stop.assert_awaited_once()
    sdk_runtime.client.stop.assert_awaited_once()
    sdk_runtime.cleanup.async_close.assert_awaited_once()
    assert runtime.client is None


async def test_restart_owns_new_worker_and_reuses_shared_maintenance_lock(sdk_runtime):
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    first = runtime._maintenance_task
    first_lock = sdk_runtime.cleanup_factory.call_args.args[2]
    await runtime.async_stop()
    assert first.done()
    await runtime.async_start()
    second = runtime._maintenance_task
    assert second is not first
    assert sdk_runtime.cleanup_factory.call_args.args[2] is first_lock
    assert [call.args[0] for call in sdk_runtime.cleanup.async_run.await_args_list] == [
        "startup",
        "startup",
    ]
    await runtime.async_stop()
    assert second.done()


@pytest.fixture
async def runtime_memory_hass(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    yield hass
    await hass.async_stop()


async def test_restart_reopens_memory_tools_and_retains_facts(
    runtime_memory_hass, sdk_runtime
):
    runtime = sdk_runtime.runtime
    runtime.hass = runtime_memory_hass
    runtime.memory = MemoryManager(runtime_memory_hass, runtime.entry.entry_id)
    runtime.entry.options["enable_shared_memory"] = True
    old_memory = runtime.memory
    try:
        await runtime.async_start()
        saved = await runtime.memory.async_tool(
            "ha_memory_save",
            {"text": "Warm reading lights", "source": "Warm", "expected_revision": 0},
            "Warm reading lights",
        )
        assert saved["status"] == "saved"
        await runtime.async_stop()
        await runtime.async_start()
        assert await runtime.memory.async_snapshot() == saved["snapshot"]
        listed = await runtime.memory.async_tool("ha_memory_list", {}, "List memories")
        assert listed["status"] == "listed"
        assert listed["snapshot"] == saved["snapshot"]
        updated = await runtime.memory.async_tool(
            "ha_memory_save",
            {
                "text": "Bright reading lights",
                "source": "Bright",
                "expected_revision": 1,
                "id": listed["snapshot"]["facts"][0]["id"],
            },
            "Bright reading lights",
        )
        assert updated["status"] == "saved"
        forgotten = await runtime.memory.async_tool(
            "ha_memory_forget",
            {"expected_revision": 2, "ids": [updated["snapshot"]["facts"][0]["id"]]},
            "Forget the reading preference",
        )
        assert forgotten["status"] == "deleted"
        assert (await old_memory.async_tool("ha_memory_list", {}, ""))[
            "status"
        ] == "unavailable"
    finally:
        await runtime.async_stop()


async def test_daily_maintenance_retries_unexpected_failure_at_next_interval(
    sdk_runtime, monkeypatch, caplog
):
    intervals, ticks = asyncio.Queue(), asyncio.Queue()
    recovered = asyncio.Event()
    failed = False

    async def sleep(seconds):
        intervals.put_nowait(seconds)
        await ticks.get()

    async def run(phase, protected):
        nonlocal failed
        if phase == "periodic":
            if not failed:
                failed = True
                raise ValueError("PRIVATE_CLEANUP_FAILURE")
            recovered.set()

    monkeypatch.setattr(sdk_runtime.module.asyncio, "sleep", sleep)
    sdk_runtime.cleanup.async_run.side_effect = run
    runtime = sdk_runtime.runtime
    await runtime.async_start()
    worker = runtime._maintenance_task
    try:
        assert await asyncio.wait_for(intervals.get(), 1) == 24 * 60 * 60
        ticks.put_nowait(None)
        assert await asyncio.wait_for(intervals.get(), 1) == 24 * 60 * 60
        assert sdk_runtime.cleanup.async_run.await_count == 2
        assert not worker.done()
        assert "ValueError" in caplog.text
        assert "PRIVATE_" not in caplog.text
        ticks.put_nowait(None)
        await asyncio.wait_for(recovered.wait(), 1)
        assert await asyncio.wait_for(intervals.get(), 1) == 24 * 60 * 60
        assert sdk_runtime.cleanup.async_run.await_count == 3
    finally:
        await runtime.async_stop()
    assert worker.cancelled()


async def test_failed_fallback_model_probe_preserves_existing_decision_models(
    sdk_runtime, monkeypatch
):
    runtime = sdk_runtime.runtime
    runtime.credentials.async_get_access_token = AsyncMock(return_value="tok")
    existing_decision = SimpleNamespace(id="decision-v1", is_default=True)
    existing_image = SimpleNamespace(id="image-v1", is_default=True)
    runtime.decision_models = [existing_decision]
    runtime.image_models = [existing_image]
    runtime.client = SimpleNamespace(
        rpc=SimpleNamespace(
            models=SimpleNamespace(
                list=AsyncMock(side_effect=RuntimeError("running client rpc failed"))
            )
        )
    )
    monkeypatch.setattr(
        sdk_runtime.module,
        "async_probe_model_catalog",
        AsyncMock(side_effect=RuntimeError("temporary client probe failed")),
    )
    with pytest.raises(RuntimeError, match="temporary client probe failed"):
        await runtime.async_list_models(force_refresh=True)
    assert runtime.decision_models == [existing_decision]
    assert runtime.image_models == [existing_image]


def test_sdk_decision_rpc_types_and_model_list_contract():
    """Verify copilot.rpc decision types, ModelList parsing, and wire decoding."""
    from copilot.rpc import (
        DecisionAnswer,
        DecisionAnswerKind,
        DecisionContext,
        DecisionContextKind,
        DecisionErrorData,
        DecisionErrorKind,
        DecisionLevel,
        DecisionModelInfo,
        DecisionModelLimits,
        DecisionOption,
        DecisionProbability,
        DecisionQuestion,
        DecisionQuestionKind,
        DecisionsAskRequest,
        DecisionsAskResult,
        ModelList,
        ServerDecisionsApi,
    )

    assert callable(getattr(ServerDecisionsApi, "ask", None))

    catalog = ModelList.from_dict(
        {
            "models": [],
            "decisionModels": [
                {
                    "id": "decision-v1",
                    "name": "Decision v1",
                    "isDefault": True,
                    "supportsRefusals": True,
                    "limits": {
                        "maxJsonDepth": 10,
                        "maxLevels": 10,
                        "maxOptions": 16,
                        "maxQuestions": 32,
                        "maxRequestBytes": 65536,
                        "minLevels": 2,
                        "minOptions": 2,
                    },
                }
            ],
        }
    )
    assert catalog.decision_models is not None
    assert len(catalog.decision_models) == 1
    dm = catalog.decision_models[0]
    assert isinstance(dm, DecisionModelInfo)
    assert dm.id == "decision-v1"
    assert dm.is_default is True
    assert dm.supports_refusals is True
    assert isinstance(dm.limits, DecisionModelLimits)
    assert dm.limits.max_questions == 32

    req = DecisionsAskRequest(
        context=DecisionContext(kind=DecisionContextKind.JSON, value={"temp": 72}),
        questions=[
            DecisionQuestion(
                kind=DecisionQuestionKind.BOOLEAN,
                name="comfortable",
                instructions="Is it comfortable?",
            ),
            DecisionQuestion(
                kind=DecisionQuestionKind.CHOICE,
                name="action",
                instructions="What to do?",
                options=[
                    DecisionOption(value="cool", description="Cool"),
                    DecisionOption(value="hold", description="Hold"),
                ],
            ),
            DecisionQuestion(
                kind=DecisionQuestionKind.SCORE,
                name="urgency",
                instructions="How urgent?",
                levels=[
                    DecisionLevel(label="0", description="Low"),
                    DecisionLevel(label="1", description="High"),
                ],
            ),
        ],
        model="decision-v1",
        timeout_ms=10000,
    )
    serialized = req.to_dict()
    assert serialized["model"] == "decision-v1"
    assert serialized["timeoutMs"] == 10000
    assert len(serialized["questions"]) == 3

    parsed = DecisionsAskResult.from_dict(
        {
            "model": "decision-v1",
            "latencyMs": 42,
            "answers": [
                {"kind": "boolean", "name": "comfortable", "probability": 0.9},
                {
                    "kind": "choice",
                    "name": "action",
                    "value": "hold",
                    "probabilities": [
                        {"value": "cool", "probability": 0.1},
                        {"value": "hold", "probability": 0.9},
                    ],
                },
                {
                    "kind": "score",
                    "name": "urgency",
                    "score": 0.2,
                    "probabilities": [
                        {"label": "0", "probability": 0.8},
                        {"label": "1", "probability": 0.2},
                    ],
                },
            ],
        }
    )
    assert isinstance(parsed.answers[0], DecisionAnswer)
    assert parsed.answers[0].kind == DecisionAnswerKind.BOOLEAN
    assert parsed.answers[1].probabilities is not None
    assert isinstance(parsed.answers[1].probabilities[0], DecisionProbability)

    err = DecisionErrorData.from_dict({"kind": "rateLimited", "retryAfterMs": 500})
    assert err.kind == DecisionErrorKind.RATE_LIMITED


@pytest.mark.asyncio
async def test_model_catalog_captures_auto_metadata_and_fallback_probe(
    monkeypatch,
) -> None:
    from copilot.rpc import ModelList

    from custom_components.github_copilot import runtime as runtime_module
    from custom_components.github_copilot.models import auto_available

    parsed = ModelList.from_dict(
        {
            "models": [],
            "auto": {
                "defaultTier": "balance",
                "providerId": "copilot",
                "tiers": [
                    {
                        "id": "balance",
                        "displayName": "Standard",
                        "description": "Balanced routing",
                        "type": "auto",
                        "fusionTier": "standard",
                        "status": {"enabled": True, "pickerVisible": True},
                    },
                    {
                        "id": "hydrafusion",
                        "displayName": "High",
                        "description": "Higher intelligence routing",
                        "type": "fusion",
                        "fusionTier": "high",
                        "status": {
                            "enabled": False,
                            "pickerVisible": True,
                            "reason": "user_not_eligible",
                        },
                    },
                    {
                        "id": "fast",
                        "displayName": "Fast",
                        "description": "Low-latency routing",
                        "type": "auto",
                        "status": {"enabled": True, "pickerVisible": False},
                    },
                ],
            },
        }
    )
    assert auto_available(parsed.auto)

    client = SimpleNamespace(
        rpc=SimpleNamespace(models=SimpleNamespace(list=AsyncMock(return_value=parsed)))
    )
    catalog = await runtime_module._async_list_model_catalog(client, "token")
    assert catalog.models == []
    assert catalog.auto is parsed.auto

    runtime = _runtime_for_models()
    runtime.client = client
    models = await runtime.async_list_models()
    assert models == []
    assert runtime.auto_metadata is parsed.auto

    # Probe fallback also populates runtime.auto_metadata.
    runtime = _runtime_for_models()

    async def failing_rpc(token: str):
        raise RuntimeError("rpc failed")

    async def probe(token: str, *, flow_id: str, hass):
        return runtime_module.ModelCatalog([], None, None, parsed.auto)

    runtime._async_list_models_rpc = failing_rpc
    monkeypatch.setattr(runtime_module, "async_probe_model_catalog", probe)
    models = await runtime.async_list_models()
    assert models == []
    assert runtime.auto_metadata is parsed.auto


async def test_quota_refresh_drained_before_client_stop_and_reload(sdk_runtime):
    runtime = sdk_runtime.runtime
    entered = asyncio.Event()
    drained = asyncio.Event()

    async def hang(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            drained.set()

    async def stop():
        assert drained.is_set()

    sdk_runtime.client.rpc.account = SimpleNamespace(get_quota=hang)
    sdk_runtime.client.stop.side_effect = stop
    runtime.credentials.async_get_access_token = AsyncMock(return_value="synthetic")
    await runtime.async_start()
    try:
        runtime.usage.async_start()
        runtime.usage.async_start()
        await asyncio.wait_for(entered.wait(), 1)
        runtime.credentials.async_get_access_token.assert_awaited_once()
    finally:
        await asyncio.wait_for(runtime.async_stop(), 1)
    assert drained.is_set()
    assert runtime.usage.quota is None
    replacement = sdk_runtime.module.CopilotRuntime(runtime.hass, runtime.entry)
    assert replacement.usage is not runtime.usage and replacement.usage.quota is None
