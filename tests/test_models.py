"""Tests for Copilot model availability and same-family fallback."""

from __future__ import annotations

from enum import Enum
from types import SimpleNamespace

import pytest

from custom_components.github_copilot.const import AUTO_MODEL_ID, AUTO_MODEL_LABEL
from custom_components.github_copilot.models import (
    AutoModel,
    auto_available,
    find_fallback_model,
    has_auto_model,
    model_family,
    model_label,
    resolve_model,
    selectable_models,
    supports_vision,
)


class _PolicyState(Enum):
    DISABLED = "disabled"
    ENABLED = "enabled"


def _model(model_id: str, state: object | None = None) -> SimpleNamespace:
    policy = SimpleNamespace(state=state) if state is not None else None
    return SimpleNamespace(id=model_id, name=model_id, policy=policy)


@pytest.mark.parametrize(
    ("model_id", "family"),
    [
        ("claude-sonnet-4.5", "claude-sonnet"),
        ("claude-sonnet-5", "claude-sonnet"),
        ("gpt-6.1-sol", "gpt-sol"),
        ("gpt-5.6-sol-fast", "gpt-sol-fast"),
        ("gpt-5.3-codex", "gpt-codex"),
        ("gemini-3.8-flash", "gemini-flash"),
        ("grok-4.7", "grok"),
        ("gpt-4o", "gpt-4o"),
    ],
)
def test_model_family_strips_version_tokens(model_id: str, family: str) -> None:
    assert model_family(model_id) == family


def test_fallback_selects_closest_model_in_same_family() -> None:
    models = [
        _model("claude-sonnet-4.5"),
        _model("claude-sonnet-5.5"),
        _model("claude-sonnet-5"),
        _model("claude-opus-6"),
        _model("gpt-6.1-sol"),
    ]

    assert find_fallback_model("claude-sonnet-4", models) == "claude-sonnet-4.5"
    assert find_fallback_model("gpt-6-sol", models) == "gpt-6.1-sol"


def test_fallback_does_not_cross_families() -> None:
    models = [_model("gpt-5.6-sol-fast"), _model("gpt-6-luna")]

    assert find_fallback_model("gpt-6-sol", models) is None


def test_disabled_models_are_not_selectable_or_fallbacks() -> None:
    models = [
        _model("claude-sonnet-5.5", _PolicyState.DISABLED),
        _model("claude-sonnet-5", "enabled"),
        _model("gpt-6-sol", "disabled"),
        _model("gpt-6-luna"),
    ]

    assert [model.id for model in selectable_models(models)] == [
        "claude-sonnet-5",
        "gpt-6-luna",
    ]
    assert find_fallback_model("claude-sonnet-4.5", models) == "claude-sonnet-5"


def test_resolve_model_reports_available_fallback_and_missing() -> None:
    models = [_model("claude-sonnet-5"), _model("gpt-6-sol", "disabled")]

    available = resolve_model("claude-sonnet-5", models)
    assert available.is_available
    assert available.model_id == "claude-sonnet-5"

    fallback = resolve_model("claude-sonnet-4.5", models)
    assert fallback.is_fallback
    assert fallback.model_id == "claude-sonnet-5"

    missing = resolve_model("gpt-6-sol", models)
    assert not missing.is_available
    assert not missing.is_fallback
    assert missing.model_id is None


def test_fallback_never_exceeds_known_price_or_uses_unknown_price():
    cheap = _model("claude-sonnet-5")
    cheap.billing = SimpleNamespace(multiplier=1)
    expensive = _model("claude-sonnet-4.6")
    expensive.billing = SimpleNamespace(multiplier=3)
    unknown = _model("claude-sonnet-4.7")
    assert (
        find_fallback_model(
            "claude-sonnet-4.5", [cheap, expensive, unknown], max_multiplier=1
        )
        == cheap.id
    )
    assert (
        find_fallback_model("claude-sonnet-4.5", [expensive, unknown], max_multiplier=1)
        is None
    )
    resolution = resolve_model("claude-sonnet-4.5", [cheap], max_multiplier=1)
    assert resolution.multiplier == 1


def test_equal_version_distance_prefers_older_model():
    assert (
        find_fallback_model("gpt-6-sol", [_model("gpt-7-sol"), _model("gpt-5-sol")])
        == "gpt-5-sol"
    )


def _auto_metadata(*tiers: tuple[str, bool, bool | None]) -> SimpleNamespace:
    return SimpleNamespace(
        default_tier="balance",
        tiers=[
            SimpleNamespace(
                id=tier_id,
                status=SimpleNamespace(enabled=enabled, picker_visible=visible),
            )
            for tier_id, enabled, visible in tiers
        ],
    )


def test_auto_available_requires_enabled_picker_visible_tier() -> None:
    assert not auto_available(None)
    assert not auto_available(SimpleNamespace(tiers=[]))
    assert not auto_available(
        _auto_metadata(("hydrafusion", False, True), ("fast", True, False))
    )
    assert auto_available(
        _auto_metadata(("balance", True, True), ("hydrafusion", False, True))
    )
    # Absent picker_visible defaults to visible per SDK schema.
    assert auto_available(_auto_metadata(("balance", True, None)))


def test_selectable_models_synthesizes_auto_for_copilot_free_and_avoids_duplicates():
    free_auto = _auto_metadata(("balance", True, True), ("hydrafusion", False, True))

    free_selectable = selectable_models([], auto=free_auto)
    assert free_selectable == [AutoModel()]
    assert free_selectable[0].id == AUTO_MODEL_ID
    assert free_selectable[0].name == AUTO_MODEL_LABEL
    assert not supports_vision(free_selectable[0])
    assert has_auto_model([], auto=free_auto)

    # Paid catalog without explicit auto entry prepends AutoModel.
    paid = [_model("gpt-6-luna")]
    assert [m.id for m in selectable_models(paid, auto=free_auto)] == [
        AUTO_MODEL_ID,
        "gpt-6-luna",
    ]

    # Explicit enabled auto model in catalog is preserved without duplication.
    explicit_auto = _model("auto")
    explicit_auto.name = "Auto"
    assert selectable_models([explicit_auto, _model("gpt-6-luna")], auto=free_auto) == [
        explicit_auto,
        _model("gpt-6-luna"),
    ]

    # Explicit disabled auto model in catalog is not re-enabled via auto metadata.
    disabled_auto = _model("auto", "disabled")
    assert [
        m.id
        for m in selectable_models(
            [disabled_auto, _model("gpt-6-luna")], auto=free_auto
        )
    ] == ["gpt-6-luna"]
    assert not has_auto_model([disabled_auto], auto=free_auto)

    # Disabled/hidden tiers do not synthesize AutoModel.
    hidden_only = _auto_metadata(("fast", True, False), ("hydrafusion", False, True))
    assert selectable_models([], auto=hidden_only) == []


def test_model_label_formats_auto_and_handles_future_copilot_fusion_rebrand() -> None:
    assert model_label(AutoModel()) == AUTO_MODEL_LABEL
    assert model_label(SimpleNamespace(id="auto", name="Auto")) == AUTO_MODEL_LABEL
    assert model_label(SimpleNamespace(id="auto", name="")) == AUTO_MODEL_LABEL
    assert (
        model_label(
            SimpleNamespace(
                id="auto", name="Auto", billing=SimpleNamespace(multiplier=0.9)
            )
        )
        == f"{AUTO_MODEL_LABEL} (0.9x)"
    )
    assert (
        model_label(SimpleNamespace(id="auto", name="Copilot Fusion"))
        == "Copilot Fusion"
    )
    assert (
        model_label(
            SimpleNamespace(
                id="gpt-6-luna",
                name="GPT-6 Luna",
                billing=SimpleNamespace(multiplier=0),
            )
        )
        == "GPT-6 Luna (0x)"
    )


def test_resolve_model_supports_auto_without_cross_family_fallback() -> None:
    free_auto = _auto_metadata(("balance", True, True))

    available = resolve_model("auto", [], auto=free_auto)
    assert available.is_available
    assert available.model_id == "auto"

    unavailable = resolve_model("auto", [], auto=None)
    assert not unavailable.is_available
    assert unavailable.model_id is None

    # Concrete configured model must not silently fall back to Auto on downgrade.
    downgraded = resolve_model("gpt-6-sol", [], auto=free_auto)
    assert not downgraded.is_available
    assert not downgraded.is_fallback
    assert downgraded.model_id is None

    # Auto never falls back to a concrete model even with a similar prefix.
    assert find_fallback_model("auto", [_model("auto-2")]) is None
