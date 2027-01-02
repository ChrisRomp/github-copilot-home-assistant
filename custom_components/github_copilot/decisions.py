"""Translate Home Assistant decision tasks to Copilot SDK decisions.ask RPC."""

from __future__ import annotations

import asyncio
import json
import logging
import math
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

from .api_errors import (
    QUOTA_EXCEEDED_ERROR,
    is_authentication_error,
    is_quota_error,
)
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
_DEFAULT_MAX_STATE_BYTES = 1_048_576
_MIN_TIMEOUT_MS = 250
_MAX_TIMEOUT_MS = 30_000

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
    try:
        serialized = json.dumps(state, ensure_ascii=False)
    except (TypeError, ValueError):
        raise HomeAssistantError(
            "Decision state could not be serialized to JSON."
        ) from None
    return DecisionContext(
        kind=DecisionContextKind.TEXT,
        text=serialized,
    )


def _primitive_json_bytes(value: Any) -> int:
    """Return a safe lower bound on the UTF-8 JSON byte length of a primitive."""
    if value is None:
        return 4
    if isinstance(value, bool):
        return 4 if value else 5
    if isinstance(value, str):
        return len(value.encode("utf-8")) + 2
    if isinstance(value, (int, float)):
        return len(str(value))
    raise HomeAssistantError("Decision state could not be serialized to JSON.")


def _add_preflight_bytes(total: int, text: str, limit: int) -> int:
    """Add UTF-8 byte length to a pre-serialization budget and enforce limit."""
    total += len(text.encode("utf-8"))
    if total > limit:
        raise HomeAssistantError(_DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE])
    return total


def _validate_state_structure(
    value: Any,
    *,
    max_depth: int | None,
    max_bytes: int,
) -> int:
    """Validate that state is acyclic and bounded in depth and expanded size.

    Runs before synchronous JSON serialization so shared-container DAGs cannot
    expand exponentially and freeze the event loop or exhaust memory.
    """
    if isinstance(value, str):
        size = len(value.encode("utf-8"))
        if size > max_bytes:
            raise HomeAssistantError(
                _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
            )
        return size
    if not isinstance(value, (dict, list, tuple)):
        size = _primitive_json_bytes(value)
        if size > max_bytes:
            raise HomeAssistantError(
                _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
            )
        return size

    active: set[int] = set()
    max_height: dict[int, int] = {}
    memo_bytes: dict[int, int] = {}
    frame_height: dict[int, int] = {}
    frame_bytes: dict[int, int] = {}
    # Stack entries: (container, depth, parent_id, is_exit)
    stack: list[tuple[Any, int, int | None, bool]] = [(value, 1, None, False)]
    while stack:
        current, depth, parent_id, is_exit = stack.pop()
        node_id = id(current)
        if is_exit:
            height = frame_height.pop(node_id)
            size = frame_bytes.pop(node_id)
            active.remove(node_id)
            max_height[node_id] = height
            memo_bytes[node_id] = size
            if parent_id is not None:
                frame_height[parent_id] = max(frame_height[parent_id], 1 + height)
                frame_bytes[parent_id] += size
                if frame_bytes[parent_id] > max_bytes:
                    raise HomeAssistantError(
                        _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
                    )
            continue

        if max_depth is not None and depth > max_depth:
            raise HomeAssistantError(
                f"Decision context exceeds the model JSON nesting limit of {max_depth}."
            )
        if node_id in active:
            raise HomeAssistantError("Decision state contains a circular reference.")
        cached_height = max_height.get(node_id)
        if cached_height is not None:
            if max_depth is not None and depth + cached_height - 1 > max_depth:
                raise HomeAssistantError(
                    "Decision context exceeds the model JSON nesting limit of "
                    f"{max_depth}."
                )
            cached_size = memo_bytes[node_id]
            if parent_id is not None:
                frame_height[parent_id] = max(
                    frame_height[parent_id], 1 + cached_height
                )
                frame_bytes[parent_id] += cached_size
                if frame_bytes[parent_id] > max_bytes:
                    raise HomeAssistantError(
                        _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
                    )
            continue

        active.add(node_id)
        frame_height[node_id] = 1
        # Account for opening/closing delimiters plus separators between items.
        item_count = len(current)
        base_size = 2 + max(0, item_count - 1)
        if base_size > max_bytes:
            raise HomeAssistantError(
                _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
            )
        frame_bytes[node_id] = base_size
        stack.append((current, depth, parent_id, True))
        next_depth = depth + 1
        if isinstance(current, dict):
            for key, child in current.items():
                if not isinstance(key, (str, int, float, bool)) and key is not None:
                    raise HomeAssistantError(
                        "Decision state could not be serialized to JSON."
                    )
                key_str = key if isinstance(key, str) else str(key)
                frame_bytes[node_id] += len(key_str.encode("utf-8")) + 3
                if frame_bytes[node_id] > max_bytes:
                    raise HomeAssistantError(
                        _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
                    )
                if isinstance(child, (dict, list, tuple)):
                    stack.append((child, next_depth, node_id, False))
                else:
                    frame_bytes[node_id] += _primitive_json_bytes(child)
                    if frame_bytes[node_id] > max_bytes:
                        raise HomeAssistantError(
                            _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
                        )
        else:
            for child in current:
                if isinstance(child, (dict, list, tuple)):
                    stack.append((child, next_depth, node_id, False))
                else:
                    frame_bytes[node_id] += _primitive_json_bytes(child)
                    if frame_bytes[node_id] > max_bytes:
                        raise HomeAssistantError(
                            _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
                        )

    return memo_bytes[id(value)]


def _clamp_timeout_ms(timeout_ms: int) -> int:
    """Clamp request timeout to the SDK's [250, 30000] ms range."""
    return max(_MIN_TIMEOUT_MS, min(int(timeout_ms), _MAX_TIMEOUT_MS))


def _limit_value(limits: Any, attr: str, default: int | None = None) -> int | None:
    """Read an optional positive integer limit from DecisionModelLimits."""
    if limits is None:
        return default
    value = getattr(limits, attr, None)
    return int(value) if isinstance(value, int) and value > 0 else default


def _validate_probability(value: Any, qid: str) -> float:
    """Parse and validate a finite probability in [0.0, 1.0]."""
    if isinstance(value, bool):
        raise HomeAssistantError(
            f"Decision model returned an invalid probability for '{qid}'."
        )
    try:
        prob = float(value)
    except (TypeError, ValueError, OverflowError):
        raise HomeAssistantError(
            f"Decision model returned an invalid probability for '{qid}'."
        ) from None
    if not math.isfinite(prob) or prob < 0.0 or prob > 1.0:
        raise HomeAssistantError(
            f"Decision model returned an invalid probability for '{qid}'."
        )
    return prob


def _validate_score(value: Any, expected_count: int, qid: str) -> float:
    """Parse and validate a finite score in [0.0, expected_count - 1]."""
    if isinstance(value, bool):
        raise HomeAssistantError(
            f"Decision model returned an invalid score for '{qid}'."
        )
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        raise HomeAssistantError(
            f"Decision model returned an invalid score for '{qid}'."
        ) from None
    max_score = float(max(0, expected_count - 1))
    if not math.isfinite(score) or score < 0.0 or score > max_score:
        raise HomeAssistantError(
            f"Decision model returned an invalid score for '{qid}'."
        )
    return score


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
    max_json_depth = _limit_value(limits, "max_json_depth")
    max_request_bytes = _limit_value(limits, "max_request_bytes")

    is_json_context = isinstance(task.state, dict) or (
        isinstance(task.state, list)
        and bool(task.state)
        and all(isinstance(item, dict) for item in task.state)
    )
    preflight_max_bytes = (
        max_request_bytes if max_request_bytes is not None else _DEFAULT_MAX_STATE_BYTES
    )
    estimated_bytes = _validate_state_structure(
        task.state,
        max_depth=max_json_depth if is_json_context else None,
        max_bytes=preflight_max_bytes,
    )
    context = _build_context(task.state)

    sdk_questions: list[DecisionQuestion] = []
    choice_key_maps: dict[str, dict[str, str]] = {}

    for qid, question in task.questions.items():
        qtype = question["type"]
        instructions = question["instructions"]
        estimated_bytes = _add_preflight_bytes(
            estimated_bytes, qid, preflight_max_bytes
        )
        estimated_bytes = _add_preflight_bytes(
            estimated_bytes, instructions, preflight_max_bytes
        )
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
                    wire_description = description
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
                    wire_description = (
                        f"{original_key}: {description}"
                        if description
                        else original_key
                    )
                estimated_bytes = _add_preflight_bytes(
                    estimated_bytes, wire_value, preflight_max_bytes
                )
                estimated_bytes = _add_preflight_bytes(
                    estimated_bytes, wire_description, preflight_max_bytes
                )
                alias_to_original[wire_value] = original_key
                options.append(
                    DecisionOption(value=wire_value, description=wire_description)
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
            levels = []
            for index, desc in enumerate(criteria_list):
                label = str(index)
                estimated_bytes = _add_preflight_bytes(
                    estimated_bytes, label, preflight_max_bytes
                )
                estimated_bytes = _add_preflight_bytes(
                    estimated_bytes, desc, preflight_max_bytes
                )
                levels.append(DecisionLevel(label=label, description=desc))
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
        context=context,
        questions=sdk_questions,
        git_hub_token=access_token,
        model=getattr(model, "id", None) if model is not None else None,
        timeout_ms=_clamp_timeout_ms(timeout_ms),
    )

    if max_request_bytes is not None:
        try:
            payload_bytes = len(
                json.dumps(request.to_dict(), ensure_ascii=False).encode("utf-8")
            )
        except (TypeError, ValueError):
            raise HomeAssistantError(
                "Decision state could not be serialized to JSON."
            ) from None
        if payload_bytes > max_request_bytes:
            raise HomeAssistantError(
                _DECISION_ERROR_MESSAGES[DecisionErrorKind.TOO_LARGE]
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
            raise HomeAssistantError("Decision model returned an unknown question ID.")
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
            answers[qid] = ai_task.NoulAnswer(
                noul=_validate_probability(answer.probability, qid)
            )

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
                wire_value = item.value if item.value is not None else item.label
                if wire_value is None or wire_value not in alias_map:
                    raise HomeAssistantError(
                        f"Decision model returned an unknown option probability "
                        f"for '{qid}'."
                    )
                original_key = alias_map[wire_value]
                if original_key in probabilities:
                    raise HomeAssistantError(
                        f"Decision model returned duplicate option probabilities "
                        f"for '{qid}'."
                    )
                probabilities[original_key] = _validate_probability(
                    item.probability, qid
                )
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
            expected_labels = {str(i): i for i in range(expected_count)}
            by_index: dict[int, float] = {}
            for item in answer.probabilities:
                if item.label is None or item.label not in expected_labels:
                    raise HomeAssistantError(
                        f"Decision model returned an invalid score level for '{qid}'."
                    )
                idx = expected_labels[item.label]
                if idx in by_index:
                    raise HomeAssistantError(
                        f"Decision model returned a duplicate score level for '{qid}'."
                    )
                by_index[idx] = _validate_probability(item.probability, qid)
            if len(by_index) != expected_count:
                raise HomeAssistantError(
                    f"Decision model returned mismatched score level probabilities "
                    f"for '{qid}'."
                )
            answers[qid] = ai_task.ScoreAnswer(
                score=_validate_score(answer.score, expected_count, qid),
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

    raw_timeout = runtime.entry.options.get(
        CONF_AI_TASK_TIMEOUT, DEFAULT_AI_TASK_TIMEOUT
    )
    if (
        not isinstance(raw_timeout, int)
        or isinstance(raw_timeout, bool)
        or raw_timeout < 1
    ):
        raise HomeAssistantError("Configure a positive AI Task timeout.")
    timeout_ms = _clamp_timeout_ms(raw_timeout * 1000)
    deadline_seconds = timeout_ms / 1000
    loop = asyncio.get_running_loop()
    deadline = loop.time() + deadline_seconds

    try:
        async with asyncio.timeout(deadline_seconds):
            force_refresh = runtime.decision_models is None
            try:
                await runtime.async_list_models(force_refresh=force_refresh)
            except ReauthenticationRequired:
                await async_start_reauth_flow(runtime.hass, runtime.entry)
                raise HomeAssistantError(
                    "GitHub Copilot authentication was rejected. "
                    "Reauthenticate in Home Assistant."
                ) from None
            except TimeoutError:
                raise
            except Exception as err:
                if is_quota_error(err):
                    if runtime.backend is not None:
                        runtime.backend.report_quota_exceeded()
                    raise HomeAssistantError(QUOTA_EXCEEDED_ERROR) from None
                if runtime.decision_models is None:
                    raise HomeAssistantError(
                        "Could not load GitHub Copilot decision models."
                    ) from None
                _LOGGER.debug(
                    "Could not refresh GitHub Copilot decision catalog (%s); "
                    "using cached decision models",
                    type(err).__name__,
                )

            model = runtime.decision_model(
                runtime.entry.options.get(CONF_DECISION_MODEL)
            )
            if model is None:
                raise HomeAssistantError(
                    "No GitHub Copilot decision model is available for this account."
                )

            try:
                access_token = await runtime.credentials.async_get_access_token()
            except ReauthenticationRequired:
                await async_start_reauth_flow(runtime.hass, runtime.entry)
                raise HomeAssistantError(
                    "GitHub Copilot authentication expired. "
                    "Reauthenticate in Home Assistant."
                ) from None
            except OAuthError:
                raise HomeAssistantError(
                    "Could not refresh GitHub Copilot credentials."
                ) from None

            request, choice_key_maps = build_decision_request(
                task,
                model=model,
                access_token=access_token,
                timeout_ms=timeout_ms,
            )

            remaining_seconds = deadline - loop.time()
            if remaining_seconds <= 0:
                raise TimeoutError
            try:
                result = await runtime.client.rpc.decisions.ask(
                    request,
                    timeout=remaining_seconds,
                )
            except TimeoutError:
                raise
            except Exception as err:
                if is_quota_error(err):
                    if runtime.backend is not None:
                        runtime.backend.report_quota_exceeded()
                    raise HomeAssistantError(QUOTA_EXCEEDED_ERROR) from None

                decision_error = _extract_decision_error(err)
                if (
                    decision_error is not None
                    and decision_error.kind == DecisionErrorKind.UNAUTHENTICATED
                ) or is_authentication_error(err):
                    await async_start_reauth_flow(runtime.hass, runtime.entry)
                    raise HomeAssistantError(
                        "GitHub Copilot authentication was rejected. "
                        "Reauthenticate in Home Assistant."
                    ) from None

                if decision_error is not None:
                    message = _DECISION_ERROR_MESSAGES.get(
                        decision_error.kind,
                        "GitHub Copilot decision evaluation failed.",
                    )
                    raise HomeAssistantError(message) from None

                _LOGGER.debug(
                    "Copilot decision evaluation failed (%s)", type(err).__name__
                )
                raise HomeAssistantError(
                    "GitHub Copilot decision evaluation failed."
                ) from None
    except TimeoutError:
        raise HomeAssistantError(
            _DECISION_ERROR_MESSAGES[DecisionErrorKind.TIMEOUT]
        ) from None

    if result.usage is not None:
        runtime.usage.async_record(result.usage)
    try:
        parsed = parse_decision_result(task, result, choice_key_maps)
    except (TypeError, ValueError, OverflowError):
        raise HomeAssistantError(
            "GitHub Copilot returned an invalid decision response."
        ) from None

    if runtime.backend is not None and callable(
        getattr(runtime.backend, "_clear_quota_issue", None)
    ):
        runtime.backend._clear_quota_issue()
    return parsed
