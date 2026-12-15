"""Translate Home Assistant decision tasks to Copilot SDK decisions.ask RPC."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from copilot.rpc import (
    DecisionAnswerKind,
    DecisionContext,
    DecisionContextKind,
    DecisionErrorData,
    DecisionErrorKind,
    DecisionLevel,
    DecisionOption,
    DecisionQuestion,
    DecisionQuestionKind,
    DecisionsAskRequest,
    DecisionsAskResult,
)
from homeassistant.components import ai_task
from homeassistant.exceptions import HomeAssistantError

from .api_errors import is_authentication_error, is_quota_error
from .auth import OAuthError, ReauthenticationRequired, async_start_reauth_flow
from .const import (
    CONF_AI_TASK_TIMEOUT,
    CONF_DECISION_MODEL,
    DEFAULT_AI_TASK_TIMEOUT,
)

if TYPE_CHECKING:
    from .runtime import CopilotRuntime

_LOGGER = logging.getLogger(__name__)

_OPTION_VALUE_RE = re.compile(r"^[A-Za-z0-9._:/@-]{1,64}$")
_DEFAULT_MAX_QUESTIONS = 32
_DEFAULT_MIN_OPTIONS = 2
_DEFAULT_MIN_LEVELS = 2
_MIN_TIMEOUT_MS = 250
_MAX_TIMEOUT_MS = 30_000
_RPC_TIMEOUT_GRACE_SECONDS = 5.0

_ATTACHMENTS_UNSUPPORTED_ERROR = (
    "GitHub Copilot decision models do not support file or image attachments yet."
)

_DECISION_ERROR_MESSAGES: dict[DecisionErrorKind, str] = {
    DecisionErrorKind.RATE_LIMITED: (
        "GitHub Copilot decision requests are being rate limited. Try again shortly."
    ),
    DecisionErrorKind.TOO_LARGE: (
        "The decision request is too large for the selected GitHub Copilot "
        "decision model."
    ),
    DecisionErrorKind.INVALID_REQUEST: (
        "GitHub Copilot rejected the decision request as invalid."
    ),
    DecisionErrorKind.TIMEOUT: "The GitHub Copilot decision request timed out.",
    DecisionErrorKind.NOT_ENABLED: (
        "GitHub Copilot decision models are not enabled in this runtime."
    ),
    DecisionErrorKind.NO_MODEL: (
        "No GitHub Copilot decision model is available for this account."
    ),
    DecisionErrorKind.OVERLOADED: (
        "GitHub Copilot is temporarily overloaded with decision requests. "
        "Try again shortly."
    ),
    DecisionErrorKind.UNAVAILABLE: (
        "GitHub Copilot decision service is temporarily unavailable."
    ),
    DecisionErrorKind.UPSTREAM_PROTOCOL: (
        "GitHub Copilot returned an invalid decision response."
    ),
}


def _build_context(state: Any) -> DecisionContext:
    """Convert HA EvaluationTask.state into a valid SDK DecisionContext."""
    if isinstance(state, str):
        return DecisionContext(kind=DecisionContextKind.TEXT, text=state)
    if isinstance(state, dict):
        return DecisionContext(kind=DecisionContextKind.JSON, value=state)
    if (
        isinstance(state, list)
        and state
        and all(isinstance(item, dict) for item in state)
    ):
        return DecisionContext(kind=DecisionContextKind.JSON, value=state)
    return DecisionContext(
        kind=DecisionContextKind.TEXT,
        text=json.dumps(state, ensure_ascii=False),
    )


def _clamp_timeout_ms(timeout_ms: int) -> int:
    """Clamp request timeout to the SDK's [250, 30000] ms range."""
    return max(_MIN_TIMEOUT_MS, min(int(timeout_ms), _MAX_TIMEOUT_MS))


def _limit_value(limits: Any, attr: str, default: int | None = None) -> int | None:
    """Read an optional positive integer limit from DecisionModelLimits."""
    if limits is None:
        return default
    value = getattr(limits, attr, None)
    return int(value) if isinstance(value, int) and value > 0 else default


def build_decision_request(
    task: ai_task.EvaluationTask,
    *,
    model: Any | None,
    access_token: str,
    timeout_ms: int,
) -> tuple[DecisionsAskRequest, dict[str, dict[str, str]]]:
    """Translate an HA EvaluationTask into an SDK DecisionsAskRequest."""
    if task.attachments:
        raise HomeAssistantError(_ATTACHMENTS_UNSUPPORTED_ERROR)

    if not task.questions:
        raise HomeAssistantError("At least one decision question is required.")

    limits = getattr(model, "limits", None)
    max_questions = _limit_value(limits, "max_questions", _DEFAULT_MAX_QUESTIONS)
    assert max_questions is not None
    if len(task.questions) > max_questions:
        raise HomeAssistantError(
            f"Decision request has {len(task.questions)} questions, exceeding the "
            f"model limit of {max_questions}."
        )

    min_options = _limit_value(limits, "min_options", _DEFAULT_MIN_OPTIONS)
    max_options = _limit_value(limits, "max_options")
    min_levels = _limit_value(limits, "min_levels", _DEFAULT_MIN_LEVELS)
    max_levels = _limit_value(limits, "max_levels")

    sdk_questions: list[DecisionQuestion] = []
    choice_key_maps: dict[str, dict[str, str]] = {}

    for qid, question in task.questions.items():
        qtype = question["type"]
        instructions = question["instructions"]
        if qtype == "noul":
            sdk_questions.append(
                DecisionQuestion(
                    kind=DecisionQuestionKind.BOOLEAN,
                    name=qid,
                    instructions=instructions,
                )
            )
        elif qtype == "choice":
            criteria: Mapping[str, str] = question["criteria"]
            count = len(criteria)
            if min_options is not None and count < min_options:
                raise HomeAssistantError(
                    f"Choice question '{qid}' has {count} options, below the "
                    f"model minimum of {min_options}."
                )
            if max_options is not None and count > max_options:
                raise HomeAssistantError(
                    f"Choice question '{qid}' has {count} options, exceeding the "
                    f"model limit of {max_options}."
                )
            reserved = {k for k in criteria if _OPTION_VALUE_RE.fullmatch(k)}
            alias_to_original: dict[str, str] = {}
            options: list[DecisionOption] = []
            alias_index = 0
            for original_key, description in criteria.items():
                if _OPTION_VALUE_RE.fullmatch(original_key):
                    wire_value = original_key
                else:
                    while True:
                        candidate = f"opt_{alias_index}"
                        alias_index += 1
                        if (
                            candidate not in reserved
                            and candidate not in alias_to_original
                        ):
                            wire_value = candidate
                            break
                alias_to_original[wire_value] = original_key
                options.append(
                    DecisionOption(value=wire_value, description=description)
                )
            choice_key_maps[qid] = alias_to_original
            sdk_questions.append(
                DecisionQuestion(
                    kind=DecisionQuestionKind.CHOICE,
                    name=qid,
                    instructions=instructions,
                    options=options,
                )
            )
        elif qtype == "score":
            criteria_list: list[str] = question["criteria"]
            count = len(criteria_list)
            if min_levels is not None and count < min_levels:
                raise HomeAssistantError(
                    f"Score question '{qid}' has {count} levels, below the "
                    f"model minimum of {min_levels}."
                )
            if max_levels is not None and count > max_levels:
                raise HomeAssistantError(
                    f"Score question '{qid}' has {count} levels, exceeding the "
                    f"model limit of {max_levels}."
                )
            levels = [
                DecisionLevel(label=str(index), description=desc)
                for index, desc in enumerate(criteria_list)
            ]
            sdk_questions.append(
                DecisionQuestion(
                    kind=DecisionQuestionKind.SCORE,
                    name=qid,
                    instructions=instructions,
                    levels=levels,
                )
            )
        else:
            raise HomeAssistantError(
                f"Unsupported decision question type '{qtype}' for question '{qid}'."
            )

    request = DecisionsAskRequest(
        context=_build_context(task.state),
        questions=sdk_questions,
        git_hub_token=access_token,
        model=getattr(model, "id", None) if model is not None else None,
        timeout_ms=_clamp_timeout_ms(timeout_ms),
    )
    return request, choice_key_maps


def parse_decision_result(
    task: ai_task.EvaluationTask,
    result: DecisionsAskResult,
    choice_key_maps: dict[str, dict[str, str]],
) -> ai_task.EvaluationTaskResult:
    """Translate an SDK DecisionsAskResult into an HA EvaluationTaskResult."""
    answers: dict[str, ai_task.EvaluationAnswer] = {}
    for answer in result.answers:
        qid = answer.name
        if qid not in task.questions:
            raise HomeAssistantError(
                f"Decision model returned an unknown question ID '{qid}'."
            )
        if qid in answers:
            raise HomeAssistantError(
                f"Decision model returned duplicate answers for question '{qid}'."
            )
        if answer.kind == DecisionAnswerKind.REFUSED:
            raise HomeAssistantError(
                f"GitHub Copilot refused to answer decision question '{qid}'."
            )

        question = task.questions[qid]
        qtype = question["type"]

        if qtype == "noul":
            if answer.kind != DecisionAnswerKind.BOOLEAN or answer.probability is None:
                raise HomeAssistantError(
                    f"Decision model returned an invalid boolean answer for '{qid}'."
                )
            answers[qid] = ai_task.NoulAnswer(noul=float(answer.probability))

        elif qtype == "choice":
            if (
                answer.kind != DecisionAnswerKind.CHOICE
                or answer.value is None
                or answer.probabilities is None
            ):
                raise HomeAssistantError(
                    f"Decision model returned an invalid choice answer for '{qid}'."
                )
            alias_map = choice_key_maps.get(qid, {})
            if answer.value not in alias_map:
                raise HomeAssistantError(
                    f"Decision model returned an unknown choice option for '{qid}'."
                )
            probabilities: dict[str, float] = {}
            for item in answer.probabilities:
                if item.value is None or item.value not in alias_map:
                    raise HomeAssistantError(
                        f"Decision model returned an unknown option probability "
                        f"for '{qid}'."
                    )
                original_key = alias_map[item.value]
                if original_key in probabilities:
                    raise HomeAssistantError(
                        f"Decision model returned duplicate option probabilities "
                        f"for '{qid}'."
                    )
                probabilities[original_key] = float(item.probability)
            expected_keys = set(question["criteria"].keys())
            if set(probabilities.keys()) != expected_keys:
                raise HomeAssistantError(
                    f"Decision model returned mismatched choice probabilities "
                    f"for '{qid}'."
                )
            answers[qid] = ai_task.ChoiceAnswer(
                choice=alias_map[answer.value],
                probabilities=probabilities,
            )

        elif qtype == "score":
            if (
                answer.kind != DecisionAnswerKind.SCORE
                or answer.score is None
                or answer.probabilities is None
            ):
                raise HomeAssistantError(
                    f"Decision model returned an invalid score answer for '{qid}'."
                )
            expected_count = len(question["criteria"])
            by_index: dict[int, float] = {}
            for item in answer.probabilities:
                if item.label is None or not item.label.isdigit():
                    raise HomeAssistantError(
                        f"Decision model returned an invalid score level for '{qid}'."
                    )
                idx = int(item.label)
                if idx < 0 or idx >= expected_count or idx in by_index:
                    raise HomeAssistantError(
                        f"Decision model returned an out-of-range or duplicate "
                        f"score level for '{qid}'."
                    )
                by_index[idx] = float(item.probability)
            if len(by_index) != expected_count:
                raise HomeAssistantError(
                    f"Decision model returned mismatched score level probabilities "
                    f"for '{qid}'."
                )
            answers[qid] = ai_task.ScoreAnswer(
                score=float(answer.score),
                probabilities=[by_index[i] for i in range(expected_count)],
            )

        else:
            raise HomeAssistantError(
                f"Unsupported decision question type '{qtype}' for question '{qid}'."
            )

    missing = sorted(set(task.questions.keys()) - set(answers.keys()))
    if missing:
        raise HomeAssistantError(
            f"Decision model omitted answers for question(s): {', '.join(missing)}."
        )

    return ai_task.EvaluationTaskResult(answers=answers)


def _extract_decision_error(err: Exception) -> DecisionErrorData | None:
    """Parse structured DecisionErrorData from a JSON-RPC error if present."""
    data = getattr(err, "data", None)
    if isinstance(data, DecisionErrorData):
        return data
    if isinstance(data, Mapping) and isinstance(data.get("kind"), str):
        try:
            return DecisionErrorData.from_dict(dict(data))
        except Exception:  # noqa: BLE001 - malformed error payload
            return None
    return None


async def async_evaluate_decision(
    runtime: CopilotRuntime, task: ai_task.EvaluationTask
) -> ai_task.EvaluationTaskResult:
    """Evaluate a Home Assistant decision task via client.rpc.decisions.ask."""
    if task.attachments:
        raise HomeAssistantError(_ATTACHMENTS_UNSUPPORTED_ERROR)

    if runtime.client is None or not runtime.is_started:
        raise HomeAssistantError("GitHub Copilot is not ready.")

    if runtime.decision_models is None:
        try:
            await runtime.async_list_models()
        except ReauthenticationRequired as err:
            await async_start_reauth_flow(runtime.hass, runtime.entry)
            raise HomeAssistantError(
                "GitHub Copilot authentication was rejected. "
                "Reauthenticate in Home Assistant."
            ) from err
        except Exception as err:
            if is_quota_error(err):
                if runtime.backend is not None:
                    runtime.backend.report_quota_exceeded()
                raise HomeAssistantError(
                    "GitHub Copilot quota exceeded. Check your AI Credits usage "
                    "and limits in GitHub, or contact your organization "
                    "administrator. See Settings > Repairs for details."
                ) from err
            raise HomeAssistantError(
                "Could not load GitHub Copilot decision models."
            ) from err

    model = runtime.decision_model(runtime.entry.options.get(CONF_DECISION_MODEL))
    if model is None:
        raise HomeAssistantError(
            "No GitHub Copilot decision model is available for this account."
        )

    try:
        access_token = await runtime.credentials.async_get_access_token()
    except ReauthenticationRequired as err:
        await async_start_reauth_flow(runtime.hass, runtime.entry)
        raise HomeAssistantError(
            "GitHub Copilot authentication expired. Reauthenticate in Home Assistant."
        ) from err
    except OAuthError as err:
        raise HomeAssistantError(
            "Could not refresh GitHub Copilot credentials."
        ) from err

    timeout_seconds = int(
        runtime.entry.options.get(CONF_AI_TASK_TIMEOUT, DEFAULT_AI_TASK_TIMEOUT)
    )
    timeout_ms = _clamp_timeout_ms(timeout_seconds * 1000)
    request, choice_key_maps = build_decision_request(
        task,
        model=model,
        access_token=access_token,
        timeout_ms=timeout_ms,
    )

    try:
        result = await runtime.client.rpc.decisions.ask(
            request,
            timeout=timeout_ms / 1000 + _RPC_TIMEOUT_GRACE_SECONDS,
        )
    except Exception as err:
        if is_quota_error(err):
            if runtime.backend is not None:
                runtime.backend.report_quota_exceeded()
            raise HomeAssistantError(
                "GitHub Copilot quota exceeded. Check your AI Credits usage and "
                "limits in GitHub, or contact your organization administrator. "
                "See Settings > Repairs for details."
            ) from err

        decision_error = _extract_decision_error(err)
        if (
            decision_error is not None
            and decision_error.kind == DecisionErrorKind.UNAUTHENTICATED
        ) or is_authentication_error(err):
            await async_start_reauth_flow(runtime.hass, runtime.entry)
            raise HomeAssistantError(
                "GitHub Copilot authentication was rejected. "
                "Reauthenticate in Home Assistant."
            ) from err

        if decision_error is not None:
            message = _DECISION_ERROR_MESSAGES.get(
                decision_error.kind,
                "GitHub Copilot decision evaluation failed.",
            )
            raise HomeAssistantError(message) from err

        if isinstance(err, TimeoutError):
            raise HomeAssistantError(
                "The GitHub Copilot decision request timed out."
            ) from err

        _LOGGER.debug("Copilot decision evaluation failed (%s)", type(err).__name__)
        raise HomeAssistantError("GitHub Copilot decision evaluation failed.") from err

    parsed = parse_decision_result(task, result, choice_key_maps)
    if runtime.backend is not None and callable(
        getattr(runtime.backend, "_clear_quota_issue", None)
    ):
        runtime.backend._clear_quota_issue()
    return parsed
