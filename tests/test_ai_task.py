"""AI Task contracts against the minimum supported Home Assistant."""

import asyncio
import inspect
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("HA_COPILOT_HA_TESTS") != "1",
    reason="Requires the pinned Home Assistant component requirements",
)


@pytest.fixture
async def ai_setup(tmp_path, monkeypatch):
    from homeassistant.components import ai_task
    from homeassistant.components.ai_task.const import DATA_PREFERENCES
    from homeassistant.core import HomeAssistant

    from custom_components.github_copilot import const
    from custom_components.github_copilot.ai_task import GitHubCopilotAITaskEntity
    from custom_components.github_copilot.const import DOMAIN

    monkeypatch.setattr(const, "IMAGE_HOST_BUDGET_VERIFIED", False)

    hass = HomeAssistant(str(tmp_path))
    hass.auth = SimpleNamespace(
        async_get_user=AsyncMock(
            return_value=SimpleNamespace(
                is_admin=True,
                permissions=SimpleNamespace(check_entity=Mock(return_value=True)),
            )
        )
    )
    hass.data[DATA_PREFERENCES] = SimpleNamespace(
        gen_data_entity_id=None,
        gen_image_entity_id=None,
        evaluate_entity_id=None,
    )
    backend = SimpleNamespace(async_generate_data=AsyncMock(return_value="Task result"))
    entry = SimpleNamespace(
        entry_id="test", options={"model": "chat", "enable_device_control": True}
    )
    entity = GitHubCopilotAITaskEntity(entry)
    entity.hass = hass
    entity.entity_id = "ai_task.github_copilot"
    entity.platform = SimpleNamespace(domain=DOMAIN)
    entity.async_write_ha_state = Mock()
    hass.data[DOMAIN] = {"test": SimpleNamespace(backend=backend)}
    hass.data[ai_task.DOMAIN] = SimpleNamespace(get_entity=Mock(return_value=entity))
    yield SimpleNamespace(
        hass=hass, entry=entry, entity=entity, backend=backend, ai_task=ai_task
    )
    await hass.async_stop()


# Each tool option must enable the caller-context guard on its own.
TOOL_MODES = {
    "device_control": {"enable_device_control": True},
    "mcp_only": {
        "enable_device_control": False,
        "enable_home_assistant_api": False,
        "mcp_servers": ["mcp-notes"],
    },
    "spook_only": {
        "enable_device_control": False,
        "enable_home_assistant_api": False,
        "enable_spook_api": True,
    },
    "selected_tool_set_only": {
        "enable_device_control": False,
        "enable_home_assistant_api": False,
        "llm_apis": ["mqtt"],
    },
    "all_tool_sets_only": {
        "enable_device_control": False,
        "enable_home_assistant_api": False,
        "llm_apis_all": True,
    },
}


def use_tool_mode(ai_setup, mode):
    ai_setup.entry.options.update(TOOL_MODES[mode])


async def test_real_service_helper_returns_result_and_records_last_used(ai_setup):
    result = await ai_setup.ai_task.async_generate_data(
        ai_setup.hass,
        entity_id=ai_setup.entity.entity_id,
        task_name="notification",
        instructions="Summarize.",
    )
    assert result.data == "Task result"
    assert result.conversation_id
    assert ai_setup.entity.state is not None
    request = ai_setup.backend.async_generate_data.await_args.args[1]
    assert request.text == "Summarize."
    assert request.context.assistant == "conversation"
    assert request.context.context is None
    assert ai_setup.entity.unique_id == "test_ai_task"


@pytest.mark.parametrize("mode", TOOL_MODES)
async def test_interleaved_callers_keep_their_own_context(ai_setup, monkeypatch, mode):
    from homeassistant.components.conversation import ChatLog
    from homeassistant.core import Context

    use_tool_mode(ai_setup, mode)

    entered = 0
    both_entered = asyncio.Event()

    async def provide(chat, context, **kwargs):
        nonlocal entered
        entered += 1
        if entered == 2:
            both_entered.set()
        await both_entered.wait()

    monkeypatch.setattr(ChatLog, "async_provide_llm_data", provide)
    await asyncio.gather(
        *(
            ai_setup.ai_task.async_generate_data(
                ai_setup.hass,
                entity_id=ai_setup.entity.entity_id,
                task_name=user,
                instructions=user,
                context=Context(user_id=user),
            )
            for user in ("alice", "bob")
        )
    )
    requests = [
        call.args[1] for call in ai_setup.backend.async_generate_data.await_args_list
    ]
    assert {request.text: request.context.context.user_id for request in requests} == {
        "alice": "alice",
        "bob": "bob",
    }


async def test_failed_preparation_does_not_leak_context_into_next_call(
    ai_setup, monkeypatch
):
    from homeassistant.components.conversation import ChatLog
    from homeassistant.core import Context
    from homeassistant.exceptions import HomeAssistantError

    monkeypatch.setattr(
        ChatLog,
        "async_provide_llm_data",
        AsyncMock(side_effect=[HomeAssistantError("Preparation failed"), None]),
    )
    with pytest.raises(HomeAssistantError, match="Preparation failed"):
        await ai_setup.ai_task.async_generate_data(
            ai_setup.hass,
            entity_id=ai_setup.entity.entity_id,
            task_name="first",
            instructions="first",
            context=Context(user_id="alice"),
        )
    await ai_setup.ai_task.async_generate_data(
        ai_setup.hass,
        entity_id=ai_setup.entity.entity_id,
        task_name="second",
        instructions="second",
        context=None,
    )
    request = ai_setup.backend.async_generate_data.await_args.args[1]
    assert request.context.context is None


@pytest.mark.parametrize("mode", TOOL_MODES)
async def test_direct_control_call_without_session_is_rejected(ai_setup, mode):
    from homeassistant.components.conversation import ChatLog
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.chat_session import current_session

    use_tool_mode(ai_setup, mode)
    token = current_session.set(None)
    try:
        with pytest.raises(HomeAssistantError, match="public task helper"):
            await ai_setup.entity._async_generate_data(
                ai_setup.ai_task.GenDataTask(name="test", instructions="test"),
                ChatLog(ai_setup.hass, "unsupported-direct-call"),
            )
        ai_setup.backend.async_generate_data.assert_not_awaited()
    finally:
        current_session.reset(token)


async def test_caller_supplied_api_is_not_executed(ai_setup):
    from homeassistant.components.conversation import ChatLog
    from homeassistant.exceptions import HomeAssistantError

    ai_setup.entry.options["enable_device_control"] = False
    with pytest.raises(HomeAssistantError, match="Caller-supplied"):
        await ai_setup.entity._async_generate_data(
            ai_setup.ai_task.GenDataTask(
                name="test", instructions="test", llm_api=Mock()
            ),
            ChatLog(ai_setup.hass, "test"),
        )
    ai_setup.backend.async_generate_data.assert_not_awaited()


@pytest.mark.parametrize("mode", TOOL_MODES)
async def test_inherited_context_cannot_authorize_direct_child_call(ai_setup, mode):
    from homeassistant.components.conversation import ChatLog
    from homeassistant.core import Context
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.chat_session import async_get_chat_session

    use_tool_mode(ai_setup, mode)
    kwargs = (
        {"context": None}
        if "context" in inspect.signature(async_get_chat_session).parameters
        else {}
    )
    with async_get_chat_session(ai_setup.hass, **kwargs) as session:
        ai_setup.entity.async_set_context(Context(user_id="parent"))

        async def child():
            for _ in range(2):
                with pytest.raises(HomeAssistantError, match="public task helper"):
                    await ai_setup.entity._async_generate_data(
                        ai_setup.ai_task.GenDataTask(
                            name="child", instructions="child"
                        ),
                        ChatLog(ai_setup.hass, session.conversation_id),
                    )

        await asyncio.create_task(child())
    ai_setup.backend.async_generate_data.assert_not_awaited()


async def test_admin_tools_also_require_task_context_provenance(ai_setup):
    from homeassistant.components.conversation import ChatLog
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.chat_session import current_session

    ai_setup.entry.options.update(
        enable_device_control=False, enable_home_assistant_api=True
    )
    token = current_session.set(None)
    try:
        with pytest.raises(HomeAssistantError, match="public task helper"):
            await ai_setup.entity._async_generate_data(
                ai_setup.ai_task.GenDataTask(name="test", instructions="test"),
                ChatLog(ai_setup.hass, "unsupported-direct-call"),
            )
        ai_setup.backend.async_generate_data.assert_not_awaited()
    finally:
        current_session.reset(token)


async def test_unverified_images_are_not_advertised_or_dispatched(ai_setup):
    from homeassistant.exceptions import HomeAssistantError

    features = ai_setup.entity.supported_features
    assert features == ai_setup.ai_task.AITaskEntityFeature.GENERATE_DATA
    with pytest.raises(
        HomeAssistantError,
        match="does not support attachments|attachments_not_supported",
    ):
        await ai_setup.ai_task.async_generate_data(
            ai_setup.hass,
            entity_id=ai_setup.entity.entity_id,
            task_name="camera",
            instructions="Describe",
            attachments=[{"media_content_id": "media-source://camera/camera.test"}],
        )
    with pytest.raises(
        HomeAssistantError,
        match="does not support generating images|generate_image_not_supported",
    ):
        await ai_setup.ai_task.async_generate_image(
            ai_setup.hass,
            entity_id=ai_setup.entity.entity_id,
            task_name="image",
            instructions="Draw",
        )
    ai_setup.backend.async_generate_data.assert_not_awaited()


async def test_ha_invalidates_supported_features_cache(ai_setup):
    feature = ai_setup.ai_task.AITaskEntityFeature
    assert ai_setup.entity.supported_features == feature.GENERATE_DATA
    ai_setup.entity._attr_supported_features |= feature.SUPPORT_ATTACHMENTS
    assert feature.SUPPORT_ATTACHMENTS in ai_setup.entity.supported_features


async def test_generation_capability_tracks_discovery_and_host_gate(
    ai_setup, monkeypatch
):
    from custom_components.github_copilot import const

    runtime = ai_setup.hass.data[const.DOMAIN]["test"]
    runtime.image_model = Mock(return_value=SimpleNamespace(id="image"))
    ai_setup.entity._refresh_features()
    assert not (
        ai_setup.entity.supported_features
        & ai_setup.ai_task.AITaskEntityFeature.GENERATE_IMAGE
    )
    monkeypatch.setattr(const, "IMAGE_HOST_BUDGET_VERIFIED", True)
    ai_setup.entity._refresh_features()
    assert (
        ai_setup.entity.supported_features
        & ai_setup.ai_task.AITaskEntityFeature.GENERATE_IMAGE
    )
    runtime.image_model.return_value = None
    ai_setup.entity._refresh_features()
    assert not (
        ai_setup.entity.supported_features
        & ai_setup.ai_task.AITaskEntityFeature.GENERATE_IMAGE
    )


async def test_migration_seeds_task_model_once_without_changing_conversation():
    from custom_components.github_copilot import async_migrate_entry

    entry = SimpleNamespace(
        version=1,
        minor_version=1,
        options={"model": "original", "prompt": "keep"},
        data={"model_billing": {"model": "original", "multiplier": 1.0}},
    )

    def update(entry, **kwargs):
        for key, value in kwargs.items():
            setattr(entry, key, value)

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=Mock(side_effect=update))
    )
    assert await async_migrate_entry(hass, entry)
    assert entry.options["ai_task_model"] == "original"
    assert entry.options["ai_task_timeout"] == 180
    assert entry.options["prompt"] == "keep"
    assert entry.data["ai_task_model_billing"] == entry.data["model_billing"]
    entry.options["model"] = "new-conversation"
    assert await async_migrate_entry(hass, entry)
    assert entry.options["ai_task_model"] == "original"
    hass.config_entries.async_update_entry.assert_called_once()


async def test_real_image_helper_publishes_bytes_through_ha_media(
    ai_setup, monkeypatch
):
    from homeassistant.components.ai_task import task as task_module
    from homeassistant.components.ai_task.const import DATA_MEDIA_SOURCE

    from custom_components.github_copilot.images import GeneratedImage

    ai_setup.entry.options["enable_device_control"] = False
    ai_setup.entity._attr_supported_features |= (
        ai_setup.ai_task.AITaskEntityFeature.GENERATE_IMAGE
    )
    ai_setup.backend.async_generate_image = AsyncMock(
        return_value=GeneratedImage(
            b"validated-image-bytes",
            "image/png",
            32,
            32,
            "native-image-model",
        )
    )
    media = SimpleNamespace(
        async_upload_media=AsyncMock(
            return_value="media-source://ai_task/image/test.png"
        ),
        async_resolve_media=AsyncMock(
            return_value=SimpleNamespace(url="/media/test.png")
        ),
    )
    ai_setup.hass.data[DATA_MEDIA_SOURCE] = media
    monkeypatch.setattr(
        task_module, "async_sign_path", lambda *args: "/signed/test.png"
    )
    result = await ai_setup.ai_task.async_generate_image(
        ai_setup.hass,
        entity_id=ai_setup.entity.entity_id,
        task_name="image",
        instructions="Draw a circle",
    )
    assert "image_data" not in result
    assert result["url"] == "/signed/test.png"
    assert result["media_source_id"] == "media-source://ai_task/image/test.png"
    assert result["width"] == result["height"] == 32
    assert result["model"] == "native-image-model"
    media.async_upload_media.assert_awaited_once()
    assert (
        media.async_upload_media.await_args.args[1].file.read()
        == b"validated-image-bytes"
    )


async def test_ai_task_setup_registers_data_and_decision_entities(ai_setup):
    from custom_components.github_copilot.ai_task import (
        GitHubCopilotAITaskEntity,
        GitHubCopilotDecisionTaskEntity,
        async_setup_entry,
    )

    added = []
    await async_setup_entry(ai_setup.hass, ai_setup.entry, added.extend)
    assert len(added) == 2
    assert isinstance(added[0], GitHubCopilotAITaskEntity)
    assert isinstance(added[1], GitHubCopilotDecisionTaskEntity)
    assert added[0].unique_id == "test_ai_task"
    assert added[1].unique_id == "test_ai_task_decisions"


async def test_decision_entity_feature_gating_tracks_models_updated_signal(ai_setup):
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    from custom_components.github_copilot.ai_task import GitHubCopilotDecisionTaskEntity
    from custom_components.github_copilot.const import DOMAIN, MODELS_UPDATED_SIGNAL

    feature = ai_setup.ai_task.AITaskEntityFeature
    runtime = ai_setup.hass.data[DOMAIN]["test"]
    runtime.decision_model = Mock(return_value=None)

    decision_entity = GitHubCopilotDecisionTaskEntity(ai_setup.entry)
    decision_entity.hass = ai_setup.hass
    decision_entity.entity_id = "ai_task.github_copilot_decisions"
    decision_entity.platform = SimpleNamespace(domain=DOMAIN)
    decision_entity.async_write_ha_state = Mock()
    await decision_entity.async_added_to_hass()
    assert decision_entity.supported_features == feature(0)

    runtime.decision_model.return_value = SimpleNamespace(id="decision-v1")
    async_dispatcher_send(ai_setup.hass, f"{MODELS_UPDATED_SIGNAL}_test")
    await ai_setup.hass.async_block_till_done()
    assert decision_entity.supported_features == feature.EVALUATE
    assert not (decision_entity.supported_features & feature.SUPPORT_ATTACHMENTS)
    assert not (decision_entity.supported_features & feature.GENERATE_DATA)
    assert not (decision_entity.supported_features & feature.GENERATE_IMAGE)

    runtime.decision_model.return_value = None
    async_dispatcher_send(ai_setup.hass, f"{MODELS_UPDATED_SIGNAL}_test")
    await ai_setup.hass.async_block_till_done()
    assert decision_entity.supported_features == feature(0)


async def test_real_evaluate_helper_runs_decisions_and_rejects_attachments(ai_setup):
    from copilot.rpc import (
        DecisionAnswer,
        DecisionAnswerKind,
        DecisionModelInfo,
        DecisionModelLimits,
        DecisionProbability,
        DecisionsAskResult,
    )
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.github_copilot.ai_task import GitHubCopilotDecisionTaskEntity
    from custom_components.github_copilot.const import DOMAIN
    from custom_components.github_copilot.decisions import async_evaluate_decision

    model = DecisionModelInfo(
        id="decision-v1",
        name="Decision v1",
        is_default=True,
        supports_refusals=True,
        limits=DecisionModelLimits(
            max_json_depth=8,
            max_levels=10,
            max_options=16,
            max_questions=32,
            max_request_bytes=65536,
            min_levels=2,
            min_options=2,
        ),
    )
    ask_mock = AsyncMock(
        return_value=DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="home", probability=0.9
                ),
                DecisionAnswer(
                    kind=DecisionAnswerKind.CHOICE,
                    name="mode",
                    value="eco",
                    probabilities=[
                        DecisionProbability(value="eco", probability=0.8),
                        DecisionProbability(value="comfort", probability=0.2),
                    ],
                ),
                DecisionAnswer(
                    kind=DecisionAnswerKind.SCORE,
                    name="urgency",
                    score=0.3,
                    probabilities=[
                        DecisionProbability(label="0", probability=0.7),
                        DecisionProbability(label="1", probability=0.3),
                    ],
                ),
            ],
            latency_ms=25,
            model="decision-v1",
        )
    )
    runtime = SimpleNamespace(
        hass=ai_setup.hass,
        entry=ai_setup.entry,
        is_started=True,
        decision_models=[model],
        decision_model=Mock(return_value=model),
        credentials=SimpleNamespace(
            async_get_access_token=AsyncMock(return_value="token")
        ),
        backend=SimpleNamespace(
            report_quota_exceeded=Mock(),
            _clear_quota_issue=Mock(),
            async_evaluate_decision=async_evaluate_decision,
        ),
        client=SimpleNamespace(
            rpc=SimpleNamespace(decisions=SimpleNamespace(ask=ask_mock))
        ),
    )
    ai_setup.hass.data[DOMAIN]["test"] = runtime

    decision_entity = GitHubCopilotDecisionTaskEntity(ai_setup.entry)
    decision_entity.hass = ai_setup.hass
    decision_entity.entity_id = "ai_task.github_copilot_decisions"
    decision_entity.platform = SimpleNamespace(domain=DOMAIN)
    decision_entity.async_write_ha_state = Mock()
    decision_entity._refresh_features()
    ai_setup.hass.data[ai_setup.ai_task.DOMAIN] = SimpleNamespace(
        get_entity=Mock(return_value=decision_entity)
    )

    result = await ai_setup.ai_task.async_evaluate(
        ai_setup.hass,
        entity_id=decision_entity.entity_id,
        task_name="route",
        state={"motion": True},
        questions={
            "home": {"type": "noul", "instructions": "Is someone home?"},
            "mode": {
                "type": "choice",
                "instructions": "Pick mode",
                "criteria": {"eco": "Save energy", "comfort": "Prioritize comfort"},
            },
            "urgency": {
                "type": "score",
                "instructions": "Rate urgency",
                "criteria": ["Low", "High"],
            },
        },
    )
    assert result.answers["home"] == ai_setup.ai_task.NoulAnswer(noul=0.9)
    assert result.answers["mode"] == ai_setup.ai_task.ChoiceAnswer(
        choice="eco", probabilities={"eco": 0.8, "comfort": 0.2}
    )
    assert result.answers["urgency"] == ai_setup.ai_task.ScoreAnswer(
        score=0.3, probabilities=[0.7, 0.3]
    )
    assert decision_entity.state is not None

    with pytest.raises(
        HomeAssistantError,
        match="does not support attachments|attachments_not_supported",
    ):
        await ai_setup.ai_task.async_evaluate(
            ai_setup.hass,
            entity_id=decision_entity.entity_id,
            task_name="with attachment",
            state={"motion": True},
            questions={"home": {"type": "noul", "instructions": "Home?"}},
            attachments=[{"media_content_id": "media-source://camera/front"}],
        )


async def test_decision_evaluation_lifecycle_admission_cancel_and_shutdown(ai_setup):
    import asyncio
    from unittest.mock import AsyncMock

    from copilot.rpc import (
        DecisionAnswer,
        DecisionAnswerKind,
        DecisionModelInfo,
        DecisionModelLimits,
        DecisionsAskResult,
    )
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.github_copilot.ai_task import GitHubCopilotDecisionTaskEntity
    from custom_components.github_copilot.backend import ConversationBackend
    from custom_components.github_copilot.const import DOMAIN, MAX_CONCURRENT_TURNS

    model = DecisionModelInfo(
        id="decision-v1",
        name="Decision v1",
        is_default=True,
        supports_refusals=True,
        limits=DecisionModelLimits(
            max_json_depth=8,
            max_levels=10,
            max_options=16,
            max_questions=32,
            max_request_bytes=65536,
            min_levels=2,
            min_options=2,
        ),
    )

    started = asyncio.Event()
    release = asyncio.Event()
    in_flight = 0

    async def slow_ask(request, *, timeout=None):
        nonlocal in_flight
        in_flight += 1
        started.set()
        try:
            await release.wait()
            return DecisionsAskResult(
                answers=[
                    DecisionAnswer(
                        kind=DecisionAnswerKind.BOOLEAN, name="home", probability=0.8
                    )
                ],
                latency_ms=10,
                model="decision-v1",
            )
        finally:
            in_flight -= 1

    client = SimpleNamespace(
        rpc=SimpleNamespace(
            decisions=SimpleNamespace(ask=AsyncMock(side_effect=slow_ask))
        )
    )
    backend = ConversationBackend(
        ai_setup.hass,
        ai_setup.entry,
        client,
        token_provider=AsyncMock(
            return_value={"kind": "token", "accessToken": "token"}
        ),
        model_lister=AsyncMock(return_value=[]),
        access_token_getter=AsyncMock(return_value="token"),
    )
    runtime = SimpleNamespace(
        hass=ai_setup.hass,
        entry=ai_setup.entry,
        is_started=True,
        decision_models=[model],
        decision_model=Mock(return_value=model),
        async_list_models=AsyncMock(return_value=[]),
        credentials=SimpleNamespace(
            async_get_access_token=AsyncMock(return_value="token")
        ),
        backend=backend,
        client=client,
    )
    ai_setup.hass.data[DOMAIN]["test"] = runtime

    decision_entity = GitHubCopilotDecisionTaskEntity(ai_setup.entry)
    decision_entity.hass = ai_setup.hass
    decision_entity.entity_id = "ai_task.github_copilot_decisions"
    decision_entity.platform = SimpleNamespace(domain=DOMAIN)
    decision_entity.async_write_ha_state = Mock()
    decision_entity._refresh_features()

    eval_task = ai_setup.ai_task.EvaluationTask(
        name="Lifecycle",
        state={"motion": True},
        questions={"home": {"type": "noul", "instructions": "Home?"}},
    )

    # 1. A single in-flight evaluation guards against concurrent AI tasks while
    #    leaving conversation slot(s) free for Assist.
    occupant = asyncio.create_task(decision_entity._async_evaluate(eval_task))
    await started.wait()
    assert in_flight == 1
    assert MAX_CONCURRENT_TURNS >= 2
    assert not backend._turn_slots.locked()
    with pytest.raises(HomeAssistantError, match="another AI Task"):
        await decision_entity._async_evaluate(eval_task)

    # 2. Caller cancellation drains cleanly and releases both _task_active and slots.
    occupant.cancel()
    with pytest.raises(asyncio.CancelledError):
        await occupant
    assert in_flight == 0
    assert not backend._task_active

    # 3. Shutdown cancels and drains an in-flight evaluation with a shutdown error.
    started.clear()
    inflight_eval = asyncio.create_task(decision_entity._async_evaluate(eval_task))
    await started.wait()
    await backend.async_stop()
    assert in_flight == 0
    with pytest.raises(HomeAssistantError, match="shutting down"):
        await inflight_eval


async def test_decision_entity_bounded_recovery_after_startup_failure(
    ai_setup, monkeypatch
):
    from copilot.rpc import DecisionModelInfo, DecisionModelLimits

    from custom_components.github_copilot import ai_task as ai_task_mod
    from custom_components.github_copilot.ai_task import GitHubCopilotDecisionTaskEntity
    from custom_components.github_copilot.const import DOMAIN

    model = DecisionModelInfo(
        id="decision-v1",
        name="Decision v1",
        is_default=True,
        supports_refusals=True,
        limits=DecisionModelLimits(
            max_json_depth=8,
            max_levels=10,
            max_options=16,
            max_questions=32,
            max_request_bytes=65536,
            min_levels=2,
            min_options=2,
        ),
    )

    callbacks = []
    unsubs = []

    def fake_track_interval(hass, callback_fn, interval):
        callbacks.append((callback_fn, interval))
        unsub = Mock()
        unsubs.append(unsub)
        return unsub

    monkeypatch.setattr(ai_task_mod, "async_track_time_interval", fake_track_interval)

    runtime = SimpleNamespace(
        hass=ai_setup.hass,
        entry=ai_setup.entry,
        is_started=True,
        decision_models=None,
        decision_model=lambda preferred_id=None: (
            runtime.decision_models[0] if runtime.decision_models else None
        ),
        backend=SimpleNamespace(_closed=False),
        async_list_models=AsyncMock(),
    )
    ai_setup.hass.data[DOMAIN]["test"] = runtime

    decision_entity = GitHubCopilotDecisionTaskEntity(ai_setup.entry)
    decision_entity.hass = ai_setup.hass
    decision_entity.entity_id = "ai_task.github_copilot_decisions"
    decision_entity.platform = SimpleNamespace(domain=DOMAIN)
    decision_entity.async_write_ha_state = Mock()

    # Unknown catalog schedules a recovery timer.
    decision_entity._refresh_features()
    assert decision_entity.supported_features == ai_setup.ai_task.AITaskEntityFeature(0)
    assert len(callbacks) == 1

    # First retry fails transiently; timer remains active.
    runtime.async_list_models.side_effect = RuntimeError("transient outage")
    await callbacks[0][0](None)
    assert runtime.async_list_models.await_count == 1
    assert not unsubs[0].called

    # Second retry populates decision_models -> enables EVALUATE and cancels timer.
    async def succeed(*, force_refresh=False):
        assert force_refresh is True
        runtime.decision_models = [model]
        decision_entity._refresh_features()
        return []

    runtime.async_list_models.side_effect = succeed
    await callbacks[0][0](None)
    assert decision_entity.supported_features == (
        ai_setup.ai_task.AITaskEntityFeature.EVALUATE
    )
    unsubs[0].assert_called_once()


async def test_decision_entity_recovery_starts_reauth_on_auth_failure(
    ai_setup, monkeypatch
):
    from custom_components.github_copilot import ai_task as ai_task_mod
    from custom_components.github_copilot import auth as auth_mod
    from custom_components.github_copilot.ai_task import GitHubCopilotDecisionTaskEntity
    from custom_components.github_copilot.auth import ReauthenticationRequired
    from custom_components.github_copilot.const import DOMAIN

    callbacks = []
    unsubs = []

    def fake_track_interval(hass, callback_fn, interval):
        callbacks.append(callback_fn)
        unsub = Mock()
        unsubs.append(unsub)
        return unsub

    reauth = AsyncMock()
    monkeypatch.setattr(ai_task_mod, "async_track_time_interval", fake_track_interval)
    monkeypatch.setattr(auth_mod, "async_start_reauth_flow", reauth)

    for err in (ReauthenticationRequired("expired"), RuntimeError("401 Unauthorized")):
        callbacks.clear()
        unsubs.clear()
        reauth.reset_mock()

        runtime = SimpleNamespace(
            hass=ai_setup.hass,
            entry=ai_setup.entry,
            is_started=True,
            decision_models=None,
            decision_model=lambda preferred_id=None: None,
            backend=SimpleNamespace(_closed=False),
            async_list_models=AsyncMock(side_effect=err),
        )
        ai_setup.hass.data[DOMAIN]["test"] = runtime

        decision_entity = GitHubCopilotDecisionTaskEntity(ai_setup.entry)
        decision_entity.hass = ai_setup.hass
        decision_entity.entity_id = "ai_task.github_copilot_decisions"
        decision_entity.platform = SimpleNamespace(domain=DOMAIN)
        decision_entity.async_write_ha_state = Mock()

        decision_entity._refresh_features()
        assert len(callbacks) == 1

        await callbacks[0](None)
        unsubs[0].assert_called_once()
        reauth.assert_awaited_once_with(ai_setup.hass, ai_setup.entry)
