"""Unit tests for Copilot decision task translation and RPC helper."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from copilot._jsonrpc import JsonRpcError
from copilot.rpc import (
    DecisionAnswer,
    DecisionAnswerKind,
    DecisionContextKind,
    DecisionErrorKind,
    DecisionModelInfo,
    DecisionModelLimits,
    DecisionProbability,
    DecisionQuestionKind,
    DecisionsAskResult,
    DecisionUsage,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("HA_COPILOT_HA_TESTS") != "1",
    reason="Requires the pinned Home Assistant component requirements",
)

if os.environ.get("HA_COPILOT_HA_TESTS") == "1":
    from homeassistant.components import ai_task
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.github_copilot.auth import (
        OAuthError,
        ReauthenticationRequired,
    )
    from custom_components.github_copilot.decisions import (
        async_evaluate_decision,
        build_decision_request,
        parse_decision_result,
    )


def _decision_model(
    model_id: str = "decision-v1",
    *,
    max_questions: int = 32,
    min_options: int = 2,
    max_options: int = 16,
    min_levels: int = 2,
    max_levels: int = 10,
) -> DecisionModelInfo:
    return DecisionModelInfo(
        id=model_id,
        name="Decision v1",
        is_default=True,
        supports_refusals=True,
        limits=DecisionModelLimits(
            max_json_depth=8,
            max_levels=max_levels,
            max_options=max_options,
            max_questions=max_questions,
            max_request_bytes=65536,
            min_levels=min_levels,
            min_options=min_options,
        ),
    )


@pytest.mark.parametrize(
    ("state", "expected_kind", "expected_text", "expected_value"),
    [
        ("Front door opened", DecisionContextKind.TEXT, "Front door opened", None),
        ({"door": "open"}, DecisionContextKind.JSON, None, {"door": "open"}),
        (
            [{"entity": "binary_sensor.door", "state": "on"}],
            DecisionContextKind.JSON,
            None,
            [{"entity": "binary_sensor.door", "state": "on"}],
        ),
        (0, DecisionContextKind.TEXT, "0", None),
        (False, DecisionContextKind.TEXT, "false", None),
        (42.5, DecisionContextKind.TEXT, "42.5", None),
        (None, DecisionContextKind.TEXT, "null", None),
        ([], DecisionContextKind.TEXT, "[]", None),
        (["a", True], DecisionContextKind.TEXT, '["a", true]', None),
    ],
)
def test_build_decision_request_maps_state_to_context(
    state, expected_kind, expected_text, expected_value
):
    task = ai_task.EvaluationTask(
        name="State test",
        state=state,
        questions={"q": {"type": "noul", "instructions": "Is it open?"}},
    )
    request, _ = build_decision_request(
        task, model=_decision_model(), access_token="tok", timeout_ms=5000
    )
    assert request.context.kind is expected_kind
    assert request.context.text == expected_text
    assert request.context.value == expected_value
    assert request.git_hub_token == "tok"
    assert request.model == "decision-v1"


def test_build_decision_request_rejects_attachments():
    task = ai_task.EvaluationTask(
        name="With attachment",
        state="hi",
        questions={"q": {"type": "noul", "instructions": "Is a person visible?"}},
        attachments=[SimpleNamespace(media_content_id="media-source://x")],
    )
    with pytest.raises(
        HomeAssistantError,
        match="do not support file or image attachments yet",
    ):
        build_decision_request(
            task, model=_decision_model(), access_token="tok", timeout_ms=5000
        )


def test_build_decision_request_enforces_limits():
    model = _decision_model(max_questions=2, max_options=2, max_levels=2)
    too_many_questions = ai_task.EvaluationTask(
        name="Too many",
        state="x",
        questions={f"q{i}": {"type": "noul", "instructions": "yes?"} for i in range(3)},
    )
    with pytest.raises(HomeAssistantError, match="exceeding the model limit of 2"):
        build_decision_request(
            too_many_questions, model=model, access_token="tok", timeout_ms=5000
        )

    too_many_options = ai_task.EvaluationTask(
        name="Too many options",
        state="x",
        questions={
            "c": {
                "type": "choice",
                "instructions": "pick",
                "criteria": {"a": "A", "b": "B", "c": "C"},
            }
        },
    )
    with pytest.raises(HomeAssistantError, match="exceeding the model limit of 2"):
        build_decision_request(
            too_many_options, model=model, access_token="tok", timeout_ms=5000
        )

    too_many_levels = ai_task.EvaluationTask(
        name="Too many levels",
        state="x",
        questions={
            "s": {
                "type": "score",
                "instructions": "rate",
                "criteria": ["low", "med", "high"],
            }
        },
    )
    with pytest.raises(HomeAssistantError, match="exceeding the model limit of 2"):
        build_decision_request(
            too_many_levels, model=model, access_token="tok", timeout_ms=5000
        )


def test_build_and_parse_noul_choice_with_aliasing_and_score():
    task = ai_task.EvaluationTask(
        name="Mixed evaluation",
        state={"temp": 72},
        questions={
            "occupied": {"type": "noul", "instructions": "Is someone home?"},
            "mode": {
                "type": "choice",
                "instructions": "Choose mode",
                "criteria": {
                    "opt_0": "Literal opt_0 key stays unaliased",
                    "Away Mode (Eco)": "Energy saving away mode",
                    "night-mode": "Night mode",
                },
            },
            "comfort": {
                "type": "score",
                "instructions": "Rate comfort",
                "criteria": ["Cold", "Comfortable", "Hot"],
            },
        },
    )
    request, choice_key_maps = build_decision_request(
        task, model=_decision_model(), access_token="tok", timeout_ms=180_000
    )
    assert request.timeout_ms == 30_000
    assert [q.kind for q in request.questions] == [
        DecisionQuestionKind.BOOLEAN,
        DecisionQuestionKind.CHOICE,
        DecisionQuestionKind.SCORE,
    ]

    choice_q = request.questions[1]
    assert choice_q.options is not None
    wire_values = [opt.value for opt in choice_q.options]
    assert wire_values[0] == "opt_0"
    assert wire_values[1] == "opt_1"  # avoids collision with literal "opt_0"
    assert wire_values[2] == "night-mode"
    assert choice_key_maps["mode"] == {
        "opt_0": "opt_0",
        "opt_1": "Away Mode (Eco)",
        "night-mode": "night-mode",
    }

    score_q = request.questions[2]
    assert score_q.levels is not None
    assert [(lvl.label, lvl.description) for lvl in score_q.levels] == [
        ("0", "Cold"),
        ("1", "Comfortable"),
        ("2", "Hot"),
    ]

    sdk_result = DecisionsAskResult(
        answers=[
            DecisionAnswer(
                kind=DecisionAnswerKind.BOOLEAN, name="occupied", probability=0.82
            ),
            DecisionAnswer(
                kind=DecisionAnswerKind.CHOICE,
                name="mode",
                value="opt_1",
                probabilities=[
                    DecisionProbability(value="opt_0", probability=0.1),
                    DecisionProbability(value="opt_1", probability=0.7),
                    DecisionProbability(value="night-mode", probability=0.2),
                ],
            ),
            DecisionAnswer(
                kind=DecisionAnswerKind.SCORE,
                name="comfort",
                score=1.1,
                probabilities=[
                    # Intentionally out of order to verify index ordering
                    DecisionProbability(label="2", probability=0.2),
                    DecisionProbability(label="0", probability=0.1),
                    DecisionProbability(label="1", probability=0.7),
                ],
            ),
        ],
        latency_ms=45,
        model="decision-v1",
    )

    parsed = parse_decision_result(task, sdk_result, choice_key_maps)
    assert parsed.answers["occupied"] == ai_task.NoulAnswer(noul=0.82)
    assert parsed.answers["mode"] == ai_task.ChoiceAnswer(
        choice="Away Mode (Eco)",
        probabilities={"opt_0": 0.1, "Away Mode (Eco)": 0.7, "night-mode": 0.2},
    )
    assert parsed.answers["comfort"] == ai_task.ScoreAnswer(
        score=1.1, probabilities=[0.1, 0.7, 0.2]
    )


def test_parse_decision_result_rejects_refused_missing_unknown_duplicate():
    task = ai_task.EvaluationTask(
        name="Errors",
        state="x",
        questions={"q1": {"type": "noul", "instructions": "yes?"}},
    )
    with pytest.raises(HomeAssistantError, match="refused.*q1"):
        parse_decision_result(
            task,
            DecisionsAskResult(
                answers=[DecisionAnswer(kind=DecisionAnswerKind.REFUSED, name="q1")],
                latency_ms=10,
                model="decision-v1",
            ),
            {},
        )

    with pytest.raises(HomeAssistantError, match="unknown question ID"):
        parse_decision_result(
            task,
            DecisionsAskResult(
                answers=[
                    DecisionAnswer(
                        kind=DecisionAnswerKind.BOOLEAN, name="other", probability=0.5
                    )
                ],
                latency_ms=10,
                model="decision-v1",
            ),
            {},
        )

    with pytest.raises(HomeAssistantError, match="duplicate answers"):
        parse_decision_result(
            task,
            DecisionsAskResult(
                answers=[
                    DecisionAnswer(
                        kind=DecisionAnswerKind.BOOLEAN, name="q1", probability=0.5
                    ),
                    DecisionAnswer(
                        kind=DecisionAnswerKind.BOOLEAN, name="q1", probability=0.5
                    ),
                ],
                latency_ms=10,
                model="decision-v1",
            ),
            {},
        )

    with pytest.raises(HomeAssistantError, match="omitted answers.*q1"):
        parse_decision_result(
            task,
            DecisionsAskResult(answers=[], latency_ms=10, model="decision-v1"),
            {},
        )


def _mock_runtime(
    *,
    ask_mock: AsyncMock | None = None,
    decision_models: list[DecisionModelInfo] | None = None,
    timeout: int = 180,
) -> SimpleNamespace:
    model_list = [_decision_model()] if decision_models is None else decision_models
    runtime = SimpleNamespace(
        hass=SimpleNamespace(data={}),
        entry=SimpleNamespace(entry_id="entry-1", options={"ai_task_timeout": timeout}),
        is_started=True,
        decision_models=model_list,
        credentials=SimpleNamespace(
            async_get_access_token=AsyncMock(return_value="secret-token")
        ),
        backend=SimpleNamespace(
            report_quota_exceeded=Mock(),
            _clear_quota_issue=Mock(),
        ),
        client=SimpleNamespace(
            rpc=SimpleNamespace(decisions=SimpleNamespace(ask=ask_mock or AsyncMock()))
        ),
        async_list_models=AsyncMock(),
    )
    runtime.decision_model = lambda preferred_id=None: (
        next((m for m in runtime.decision_models or [] if m.id == preferred_id), None)
        or next((m for m in runtime.decision_models or [] if m.is_default), None)
        or ((runtime.decision_models or [None])[0])
    )
    return runtime


async def test_async_evaluate_decision_clamps_timeout_and_clears_quota():
    ask_mock = AsyncMock(
        return_value=DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="q", probability=0.9
                )
            ],
            latency_ms=12,
            model="decision-v1",
            usage=DecisionUsage(input_tokens=5, output_tokens=2),
        )
    )
    runtime = _mock_runtime(ask_mock=ask_mock, timeout=180)
    runtime.usage = Mock()
    task = ai_task.EvaluationTask(
        name="Check",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )
    result = await async_evaluate_decision(runtime, task)
    assert result.answers["q"] == ai_task.NoulAnswer(noul=0.9)
    called_request = ask_mock.await_args.args[0]
    runtime.usage.async_record.assert_called_once_with(ask_mock.return_value.usage)
    assert called_request.timeout_ms == 30_000
    assert 0.05 <= ask_mock.await_args.kwargs["timeout"] <= 30.0
    runtime.backend._clear_quota_issue.assert_called_once()


@pytest.mark.parametrize(
    ("kind", "expected_match"),
    [
        (DecisionErrorKind.RATE_LIMITED, "rate limited"),
        (DecisionErrorKind.TOO_LARGE, "too large"),
        (DecisionErrorKind.INVALID_REQUEST, "invalid"),
        (DecisionErrorKind.TIMEOUT, "timed out"),
        (DecisionErrorKind.NOT_ENABLED, "not enabled"),
        (DecisionErrorKind.NO_MODEL, "No GitHub Copilot decision model"),
        (DecisionErrorKind.OVERLOADED, "overloaded"),
        (DecisionErrorKind.UNAVAILABLE, "unavailable"),
        (DecisionErrorKind.UPSTREAM_PROTOCOL, "invalid decision response"),
    ],
)
async def test_async_evaluate_decision_maps_decision_error_kinds(kind, expected_match):
    ask_mock = AsyncMock(
        side_effect=JsonRpcError(
            -32000, "secret-token leaked details", data={"kind": kind.value}
        )
    )
    runtime = _mock_runtime(ask_mock=ask_mock)
    task = ai_task.EvaluationTask(
        name="Err",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )
    with pytest.raises(HomeAssistantError, match=expected_match) as exc:
        await async_evaluate_decision(runtime, task)
    assert "secret-token" not in str(exc.value)


async def test_async_evaluate_decision_triggers_reauth_on_unauthenticated(monkeypatch):
    from custom_components.github_copilot import decisions as decisions_module

    reauth = AsyncMock()
    monkeypatch.setattr(decisions_module, "async_start_reauth_flow", reauth)
    ask_mock = AsyncMock(
        side_effect=JsonRpcError(
            -32000,
            "Bad credentials",
            data={"kind": DecisionErrorKind.UNAUTHENTICATED.value},
        )
    )
    runtime = _mock_runtime(ask_mock=ask_mock)
    task = ai_task.EvaluationTask(
        name="Auth",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )
    with pytest.raises(HomeAssistantError, match="Reauthenticate"):
        await async_evaluate_decision(runtime, task)
    reauth.assert_awaited_once_with(runtime.hass, runtime.entry)


async def test_async_evaluate_decision_reports_quota_error():
    ask_mock = AsyncMock(side_effect=RuntimeError("Quota exceeded"))
    runtime = _mock_runtime(ask_mock=ask_mock)
    task = ai_task.EvaluationTask(
        name="Quota",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )
    with pytest.raises(HomeAssistantError, match="quota exceeded"):
        await async_evaluate_decision(runtime, task)
    runtime.backend.report_quota_exceeded.assert_called_once()


async def test_async_evaluate_decision_handles_credential_errors(monkeypatch):
    from custom_components.github_copilot import decisions as decisions_module

    reauth = AsyncMock()
    monkeypatch.setattr(decisions_module, "async_start_reauth_flow", reauth)
    runtime = _mock_runtime()
    runtime.credentials.async_get_access_token = AsyncMock(
        side_effect=ReauthenticationRequired("expired")
    )
    task = ai_task.EvaluationTask(
        name="Creds",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )
    with pytest.raises(HomeAssistantError, match="expired"):
        await async_evaluate_decision(runtime, task)
    reauth.assert_awaited_once()

    runtime.credentials.async_get_access_token = AsyncMock(
        side_effect=OAuthError("network")
    )
    with pytest.raises(HomeAssistantError, match="refresh"):
        await async_evaluate_decision(runtime, task)


async def test_async_evaluate_decision_passes_configured_decision_model():
    ask_mock = AsyncMock(
        return_value=DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN,
                    name="q",
                    probability=0.9,
                )
            ],
            latency_ms=10,
            model="decision-fast",
        )
    )
    runtime = _mock_runtime(
        decision_models=[
            _decision_model(model_id="decision-default"),
            _decision_model(model_id="decision-fast"),
        ],
        ask_mock=ask_mock,
    )
    runtime.entry.options["decision_model"] = "decision-fast"
    task = ai_task.EvaluationTask(
        name="Preferred model",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )
    result = await async_evaluate_decision(runtime, task)
    request = ask_mock.call_args.args[0]
    assert request.model == "decision-fast"
    assert result.answers["q"] == ai_task.NoulAnswer(noul=0.9)


def test_build_decision_request_enforces_depth_and_byte_limits():
    tight_model = DecisionModelInfo(
        id="decision-tight",
        name="Tight",
        is_default=True,
        supports_refusals=True,
        limits=DecisionModelLimits(
            max_json_depth=2,
            max_levels=5,
            max_options=5,
            max_questions=5,
            max_request_bytes=300,
            min_levels=2,
            min_options=2,
        ),
    )
    deep_task = ai_task.EvaluationTask(
        name="Deep",
        state={"a": {"b": {"c": 1}}},
        questions={"q": {"type": "noul", "instructions": "Deep?"}},
    )
    with pytest.raises(HomeAssistantError, match="JSON nesting limit"):
        build_decision_request(
            deep_task, model=tight_model, access_token="tok", timeout_ms=5000
        )

    large_task = ai_task.EvaluationTask(
        name="Large",
        state="x" * 500,
        questions={"q": {"type": "noul", "instructions": "Large?"}},
    )
    with pytest.raises(HomeAssistantError, match="too large"):
        build_decision_request(
            large_task, model=tight_model, access_token="tok", timeout_ms=5000
        )

    # Cyclic dict terminates immediately without hanging the event loop.
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic
    cyclic_task = ai_task.EvaluationTask(
        name="Cyclic",
        state=cyclic,
        questions={"q": {"type": "noul", "instructions": "Cyclic?"}},
    )
    with pytest.raises(HomeAssistantError, match="circular reference|JSON nesting"):
        build_decision_request(
            cyclic_task, model=_decision_model(), access_token="tok", timeout_ms=5000
        )

    # Deep shared-container DAG terminates in linear time instead of exponential visits.
    dag: dict[str, object] = {"leaf": 1}
    for _ in range(30):
        dag = {"left": dag, "right": dag}
    dag_task = ai_task.EvaluationTask(
        name="DAG",
        state=dag,
        questions={"q": {"type": "noul", "instructions": "DAG?"}},
    )
    with pytest.raises(HomeAssistantError, match="JSON nesting limit"):
        build_decision_request(
            dag_task, model=_decision_model(), access_token="tok", timeout_ms=5000
        )


def test_parse_decision_result_accepts_label_shaped_choice_probabilities():
    task = ai_task.EvaluationTask(
        name="Choice",
        state="ok",
        questions={
            "mode": {
                "type": "choice",
                "instructions": "Pick",
                "criteria": {"eco": "Eco", "comfort": "Comfort"},
            }
        },
    )
    _, maps = build_decision_request(
        task, model=_decision_model(), access_token="tok", timeout_ms=5000
    )
    result = DecisionsAskResult(
        answers=[
            DecisionAnswer(
                kind=DecisionAnswerKind.CHOICE,
                name="mode",
                value="eco",
                probabilities=[
                    DecisionProbability(label="eco", probability=0.75),
                    DecisionProbability(label="comfort", probability=0.25),
                ],
            )
        ],
        latency_ms=10,
        model="decision-v1",
    )
    parsed = parse_decision_result(task, result, maps)
    assert parsed.answers["mode"] == ai_task.ChoiceAnswer(
        choice="eco", probabilities={"eco": 0.75, "comfort": 0.25}
    )


def test_parse_decision_result_sanitizes_unknown_qid_and_validates_numbers():
    task = ai_task.EvaluationTask(
        name="Validate",
        state="ok",
        questions={
            "flag": {"type": "noul", "instructions": "Flag?"},
            "lvl": {
                "type": "score",
                "instructions": "Level?",
                "criteria": ["Low", "High"],
            },
        },
    )
    # Unknown question ID must not echo remote value.
    unknown = DecisionsAskResult(
        answers=[
            DecisionAnswer(
                kind=DecisionAnswerKind.BOOLEAN,
                name="SECRET_REMOTE_QID",
                probability=0.5,
            )
        ],
        latency_ms=5,
        model="decision-v1",
    )
    with pytest.raises(HomeAssistantError, match="unknown question ID") as exc:
        parse_decision_result(task, unknown, {})
    assert "SECRET_REMOTE_QID" not in str(exc.value)

    # Non-finite / out-of-range probability rejected.
    for bad_prob in (float("nan"), float("inf"), -0.1, 1.1, True):
        bad_res = DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="flag", probability=bad_prob
                ),
                DecisionAnswer(
                    kind=DecisionAnswerKind.SCORE,
                    name="lvl",
                    score=0.5,
                    probabilities=[
                        DecisionProbability(label="0", probability=0.5),
                        DecisionProbability(label="1", probability=0.5),
                    ],
                ),
            ],
            latency_ms=5,
            model="decision-v1",
        )
        with pytest.raises(HomeAssistantError, match="invalid probability"):
            parse_decision_result(task, bad_res, {})

    # Non-finite / boolean / out-of-range score rejected.
    for bad_score in (
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        -0.01,
        1.01,
        2.0,
    ):
        bad_score_res = DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="flag", probability=0.5
                ),
                DecisionAnswer(
                    kind=DecisionAnswerKind.SCORE,
                    name="lvl",
                    score=bad_score,
                    probabilities=[
                        DecisionProbability(label="0", probability=0.5),
                        DecisionProbability(label="1", probability=0.5),
                    ],
                ),
            ],
            latency_ms=5,
            model="decision-v1",
        )
        with pytest.raises(HomeAssistantError, match="invalid score"):
            parse_decision_result(task, bad_score_res, {})

    # Both score boundaries (0.0 and levels - 1) are accepted.
    for boundary_score in (0.0, 1.0):
        boundary_res = DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="flag", probability=0.5
                ),
                DecisionAnswer(
                    kind=DecisionAnswerKind.SCORE,
                    name="lvl",
                    score=boundary_score,
                    probabilities=[
                        DecisionProbability(label="0", probability=0.5),
                        DecisionProbability(label="1", probability=0.5),
                    ],
                ),
            ],
            latency_ms=5,
            model="decision-v1",
        )
        parsed = parse_decision_result(task, boundary_res, {})
        assert parsed.answers["lvl"] == ai_task.ScoreAnswer(
            score=boundary_score, probabilities=[0.5, 0.5]
        )

    # Unicode digit score label rejected cleanly (not uncaught ValueError).
    unicode_label = DecisionsAskResult(
        answers=[
            DecisionAnswer(
                kind=DecisionAnswerKind.BOOLEAN, name="flag", probability=0.5
            ),
            DecisionAnswer(
                kind=DecisionAnswerKind.SCORE,
                name="lvl",
                score=0.5,
                probabilities=[
                    DecisionProbability(label="²", probability=0.5),
                    DecisionProbability(label="1", probability=0.5),
                ],
            ),
        ],
        latency_ms=5,
        model="decision-v1",
    )
    with pytest.raises(HomeAssistantError, match="invalid score level"):
        parse_decision_result(task, unicode_label, {})


async def test_async_evaluate_decision_enforces_local_deadline_and_suppresses_cause():
    import asyncio

    async def hanging_ask(request, *, timeout=None):
        await asyncio.sleep(10)

    runtime = _mock_runtime(ask_mock=AsyncMock(side_effect=hanging_ask), timeout=1)
    task = ai_task.EvaluationTask(
        name="Timeout",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Slow?"}},
    )
    with pytest.raises(HomeAssistantError, match="timed out") as exc:
        await asyncio.wait_for(async_evaluate_decision(runtime, task), timeout=2.5)
    assert exc.value.__cause__ is None


async def test_async_evaluate_decision_lazy_discovery_force_refresh_and_errors(
    monkeypatch,
):
    from custom_components.github_copilot import decisions as decisions_module

    reauth = AsyncMock()
    monkeypatch.setattr(decisions_module, "async_start_reauth_flow", reauth)

    task = ai_task.EvaluationTask(
        name="Lazy",
        state="ok",
        questions={"q": {"type": "noul", "instructions": "Good?"}},
    )

    # 1. Lazy discovery forces refresh when decision_models is None.
    ask_mock = AsyncMock(
        return_value=DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="q", probability=0.7
                )
            ],
            latency_ms=8,
            model="decision-v1",
        )
    )
    runtime = _mock_runtime(decision_models=[], ask_mock=ask_mock)
    runtime.decision_models = None

    async def populate(*, force_refresh=False):
        assert force_refresh is True
        runtime.decision_models = [_decision_model()]
        return []

    runtime.async_list_models = AsyncMock(side_effect=populate)
    res = await async_evaluate_decision(runtime, task)
    assert res.answers["q"] == ai_task.NoulAnswer(noul=0.7)

    # 2. Lazy discovery reauth error triggers reauth and suppresses cause.
    runtime.decision_models = None
    runtime.async_list_models = AsyncMock(
        side_effect=ReauthenticationRequired("raw secret token")
    )
    with pytest.raises(HomeAssistantError, match="Reauthenticate") as exc:
        await async_evaluate_decision(runtime, task)
    assert exc.value.__cause__ is None
    reauth.assert_awaited_once_with(runtime.hass, runtime.entry)

    # 3. Lazy discovery quota error reports Repair and suppresses cause.
    runtime.decision_models = None
    runtime.async_list_models = AsyncMock(side_effect=RuntimeError("Quota exceeded"))
    with pytest.raises(HomeAssistantError, match="quota exceeded") as exc:
        await async_evaluate_decision(runtime, task)
    assert exc.value.__cause__ is None
    runtime.backend.report_quota_exceeded.assert_called_once()

    # 4. RPC error suppresses raw cause.
    runtime.decision_models = [_decision_model()]
    runtime.async_list_models = AsyncMock(return_value=[])
    runtime.client.rpc.decisions.ask = AsyncMock(
        side_effect=RuntimeError("upstream secret payload")
    )
    with pytest.raises(HomeAssistantError, match="evaluation failed") as exc:
        await async_evaluate_decision(runtime, task)
    assert exc.value.__cause__ is None


def test_sdk_decision_rpc_types_and_model_list_contract():
    """Verify copilot.rpc decision types, ModelList parsing, and wire decoding."""
    from copilot.rpc import (
        DecisionContext,
        DecisionContextKind,
        DecisionErrorData,
        DecisionLevel,
        DecisionOption,
        DecisionQuestion,
        DecisionQuestionKind,
        DecisionsAskRequest,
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

    ha_task = ai_task.EvaluationTask(
        name="Climate check",
        state={"temp": 72},
        questions={
            "comfortable": {"type": "noul", "instructions": "Comfortable?"},
            "action": {
                "type": "choice",
                "instructions": "What to do?",
                "criteria": {"cool": "Cool", "hold": "Hold"},
            },
            "urgency": {
                "type": "score",
                "instructions": "How urgent?",
                "criteria": ["Low", "High"],
            },
        },
    )
    _, choice_key_maps = build_decision_request(
        ha_task, model=None, access_token="test-token", timeout_ms=10000
    )
    evaluated = parse_decision_result(ha_task, parsed, choice_key_maps)
    assert evaluated.answers["comfortable"] == ai_task.NoulAnswer(noul=0.9)
    assert evaluated.answers["action"] == ai_task.ChoiceAnswer(
        choice="hold", probabilities={"cool": 0.1, "hold": 0.9}
    )
    assert evaluated.answers["urgency"] == ai_task.ScoreAnswer(
        score=0.2, probabilities=[0.8, 0.2]
    )

    err = DecisionErrorData.from_dict({"kind": "rateLimited", "retryAfterMs": 500})
    assert err.kind == DecisionErrorKind.RATE_LIMITED


def test_shared_container_dag_rejected_before_serialization(monkeypatch):
    """A shared-container DAG must fail before json.dumps or to_dict runs."""
    import custom_components.github_copilot.decisions as decisions_mod

    # Build a small depth-5 DAG that expands to 4^5 = 1024 copies of a 200-byte payload
    # (~200 KB), well over max_request_bytes=65536, while having only 6 unique objects.
    leaf = {"payload": "x" * 200}
    node: object = leaf
    for _ in range(5):
        node = [node, node, node, node]

    json_task = ai_task.EvaluationTask(
        name="JSON DAG bomb",
        state={"root": node},
        questions={"ok": {"type": "noul", "instructions": "OK?"}},
    )
    text_dag_task = ai_task.EvaluationTask(
        name="Text DAG bomb",
        state=[node, "marker"],
        questions={"ok": {"type": "noul", "instructions": "OK?"}},
    )

    dumps_called = False

    def fail_if_called(*args, **kwargs):
        nonlocal dumps_called
        dumps_called = True
        raise AssertionError("json.dumps should not be called for an oversized DAG")

    monkeypatch.setattr(decisions_mod.json, "dumps", fail_if_called)

    for task in (json_task, text_dag_task):
        with pytest.raises(HomeAssistantError, match="too large"):
            build_decision_request(
                task,
                model=_decision_model(),
                access_token="tok",
                timeout_ms=5000,
            )
    assert not dumps_called


def test_aliased_choice_options_preserve_original_labels_in_description():
    task = ai_task.EvaluationTask(
        name="Doors",
        state="Front Door opened",
        questions={
            "door": {
                "type": "choice",
                "instructions": "Which door?",
                "criteria": {
                    "Front Door": "Entry sensor",
                    "Back Door": "Entry sensor",
                    "Side Gate": "",
                },
            }
        },
    )
    req, key_maps = build_decision_request(
        task, model=_decision_model(), access_token="tok", timeout_ms=5000
    )
    options = req.questions[0].options
    assert options is not None
    assert [(o.value, o.description) for o in options] == [
        ("opt_0", "Front Door: Entry sensor"),
        ("opt_1", "Back Door: Entry sensor"),
        ("opt_2", "Side Gate"),
    ]
    assert key_maps["door"] == {
        "opt_0": "Front Door",
        "opt_1": "Back Door",
        "opt_2": "Side Gate",
    }


async def test_async_evaluate_decision_honors_catalog_cache_expiry():
    model = _decision_model()
    ask = AsyncMock(
        return_value=DecisionsAskResult(
            answers=[
                DecisionAnswer(
                    kind=DecisionAnswerKind.BOOLEAN, name="ok", probability=0.75
                )
            ],
            latency_ms=10,
            model="decision-v1",
        )
    )
    list_models = AsyncMock(return_value=[])
    runtime = SimpleNamespace(
        hass=SimpleNamespace(),
        entry=SimpleNamespace(options={"ai_task_timeout": 10}),
        is_started=True,
        decision_models=[model],
        decision_model=Mock(return_value=model),
        async_list_models=list_models,
        credentials=SimpleNamespace(
            async_get_access_token=AsyncMock(return_value="tok")
        ),
        backend=None,
        client=SimpleNamespace(rpc=SimpleNamespace(decisions=SimpleNamespace(ask=ask))),
    )
    task = ai_task.EvaluationTask(
        name="Cache check",
        state="ok",
        questions={"ok": {"type": "noul", "instructions": "OK?"}},
    )
    await async_evaluate_decision(runtime, task)
    list_models.assert_awaited_once_with(force_refresh=False)


async def test_oauth_refresh_and_persistence_shielded_from_decision_timeout(
    monkeypatch,
):
    import asyncio
    import time

    from custom_components.github_copilot import auth as auth_mod
    from custom_components.github_copilot.auth import CredentialStore
    from custom_components.github_copilot.const import (
        AUTH_METHOD_OAUTH,
        CONF_ACCESS_TOKEN,
        CONF_ACCESS_TOKEN_EXPIRES_AT,
        CONF_AUTH_METHOD,
        CONF_REFRESH_TOKEN,
        CONF_REFRESH_TOKEN_EXPIRES_AT,
    )

    refresh_started = asyncio.Event()
    finish_refresh = asyncio.Event()
    updated_entries: list[dict] = []

    async def slow_refresh(session, *, client_id, refresh_token):
        refresh_started.set()
        await finish_refresh.wait()
        return {
            CONF_AUTH_METHOD: AUTH_METHOD_OAUTH,
            CONF_ACCESS_TOKEN: "rotated-access-token",
            CONF_ACCESS_TOKEN_EXPIRES_AT: int(time.time()) + 3600,
            CONF_REFRESH_TOKEN: "rotated-refresh-token",
            CONF_REFRESH_TOKEN_EXPIRES_AT: int(time.time()) + 86400,
        }

    monkeypatch.setattr(auth_mod, "refresh_oauth_token", slow_refresh)
    monkeypatch.setattr(
        "homeassistant.helpers.aiohttp_client.async_get_clientsession",
        lambda hass: SimpleNamespace(),
    )

    entry = SimpleNamespace(
        entry_id="entry-1",
        data={
            CONF_AUTH_METHOD: AUTH_METHOD_OAUTH,
            CONF_ACCESS_TOKEN: "expired-access-token",
            CONF_ACCESS_TOKEN_EXPIRES_AT: int(time.time()) - 10,
            CONF_REFRESH_TOKEN: "old-refresh-token",
            CONF_REFRESH_TOKEN_EXPIRES_AT: int(time.time()) + 86400,
        },
        options={"ai_task_timeout": 1},
    )

    def update_entry(target, *, data):
        target.data = data
        updated_entries.append(dict(data))

    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_update_entry=update_entry),
    )
    store = CredentialStore(hass, entry, client_id="client-123")

    model = _decision_model()
    runtime = SimpleNamespace(
        hass=hass,
        entry=entry,
        is_started=True,
        decision_models=[model],
        decision_model=Mock(return_value=model),
        async_list_models=AsyncMock(return_value=[]),
        credentials=store,
        backend=None,
        client=SimpleNamespace(
            rpc=SimpleNamespace(decisions=SimpleNamespace(ask=AsyncMock()))
        ),
    )
    task = ai_task.EvaluationTask(
        name="Timeout during refresh",
        state="ok",
        questions={"ok": {"type": "noul", "instructions": "OK?"}},
    )

    # Trigger timeout after 50ms while OAuth rotation is in flight.
    monkeypatch.setattr(
        "custom_components.github_copilot.decisions._clamp_timeout_ms",
        lambda _ms: 50,
    )

    eval_coro = asyncio.create_task(async_evaluate_decision(runtime, task))
    await refresh_started.wait()
    await asyncio.sleep(0.1)
    finish_refresh.set()

    with pytest.raises(HomeAssistantError, match="timed out"):
        await eval_coro

    # Rotated tokens MUST have been persisted despite the decision timeout.
    assert len(updated_entries) == 1
    assert entry.data[CONF_ACCESS_TOKEN] == "rotated-access-token"
    assert entry.data[CONF_REFRESH_TOKEN] == "rotated-refresh-token"


def test_build_request_rejects_oversized_question_text_before_serialization(
    monkeypatch,
):
    from copilot.rpc import DecisionsAskRequest

    model = _decision_model()
    model.limits.max_request_bytes = 128
    monkeypatch.setattr(
        DecisionsAskRequest,
        "to_dict",
        Mock(side_effect=AssertionError("to_dict should not run for oversized text")),
    )

    large_instructions_task = ai_task.EvaluationTask(
        name="Huge instructions",
        state="ok",
        questions={"q1": {"type": "noul", "instructions": "x" * 200}},
    )
    with pytest.raises(HomeAssistantError, match="too large"):
        build_decision_request(
            large_instructions_task,
            model=model,
            access_token="tok",
            timeout_ms=1000,
        )

    large_option_task = ai_task.EvaluationTask(
        name="Huge option",
        state="ok",
        questions={
            "q1": {
                "type": "choice",
                "instructions": "Pick",
                "criteria": {"a": "y" * 200, "b": "short"},
            }
        },
    )
    with pytest.raises(HomeAssistantError, match="too large"):
        build_decision_request(
            large_option_task,
            model=model,
            access_token="tok",
            timeout_ms=1000,
        )


async def test_evaluate_decision_rejects_exhausted_deadline_before_dispatch(
    monkeypatch,
):
    import time

    from custom_components.github_copilot import decisions as decisions_mod

    model = _decision_model()
    ask = AsyncMock()
    runtime = SimpleNamespace(
        hass=SimpleNamespace(),
        entry=SimpleNamespace(options={"ai_task_timeout": 1}),
        is_started=True,
        decision_models=[model],
        decision_model=Mock(return_value=model),
        async_list_models=AsyncMock(return_value=[]),
        credentials=SimpleNamespace(
            async_get_access_token=AsyncMock(return_value="tok")
        ),
        backend=None,
        client=SimpleNamespace(rpc=SimpleNamespace(decisions=SimpleNamespace(ask=ask))),
    )
    task = ai_task.EvaluationTask(
        name="Expired before dispatch",
        state="ok",
        questions={"ok": {"type": "noul", "instructions": "OK?"}},
    )

    real_build = decisions_mod.build_decision_request

    def slow_build(*args, **kwargs):
        time.sleep(0.05)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(decisions_mod, "_clamp_timeout_ms", lambda _ms: 20)
    monkeypatch.setattr(decisions_mod, "build_decision_request", slow_build)

    with pytest.raises(HomeAssistantError, match="timed out"):
        await async_evaluate_decision(runtime, task)

    ask.assert_not_awaited()
