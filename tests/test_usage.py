"""SDK accounting and account quota boundaries (no GitHub calls)."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from copilot.rpc import AccountGetQuotaResult, AccountQuotaSnapshot
from copilot.session_events import (
    AiCreditsStatus,
    AssistantUsageCopilotUsage,
    AssistantUsageData,
    ModelProviderKind,
    ModelProviderRef,
    ProviderQuotaAccessState,
    ProviderQuotaBudgetMetadata,
    ProviderQuotaCapacityState,
    ProviderQuotaState,
    ProviderQuotaUnit,
    SessionQuotaObservationData,
)


@pytest.mark.parametrize(
    ("amount", "status", "expected"),
    [
        (None, AiCreditsStatus.COMPLETE, None),
        (None, None, None),
        (0, AiCreditsStatus.UNAVAILABLE, None),
        (0, AiCreditsStatus.COMPLETE, Decimal(0)),
        (1_500_000_001, AiCreditsStatus.PARTIAL, Decimal("1.500000001")),
        (1, None, Decimal("0.000000001")),
        (-1, None, None),
        (float("nan"), None, None),
    ],
)
def test_missing_amount_is_unknown(amount, status, expected):
    from custom_components.github_copilot.usage import Usage

    data = AssistantUsageData(
        model="private",
        input_tokens=42,
        output_tokens=3,
        cache_read_tokens=20,
        cache_write_tokens=2,
        reasoning_tokens=1,
        cost=10,
        ai_credits_status=status,
        copilot_usage=AssistantUsageCopilotUsage(amount)
        if amount is not None
        else None,
    )
    usage = Usage.from_call(data)
    assert usage.input_tokens == 42
    assert usage.output_tokens == 3
    assert usage.ai_credits == expected
    assert "private" not in repr(usage)


@pytest.fixture
def snapshot():
    return AccountQuotaSnapshot(
        entitlement_requests=200,
        is_unlimited_entitlement=False,
        used_requests=75,
        remaining_percentage=62.5,
        overage=0,
        overage_allowed_with_exhausted_quota=False,
        usage_allowed_with_exhausted_quota=False,
        reset_date="2027-02-01",
    )


def observation(unit, *, unlimited=False):
    return ProviderQuotaState(
        provider=ModelProviderRef("copilot", ModelProviderKind.COPILOT, "private"),
        quota_id="premium_interactions",
        access_state=ProviderQuotaAccessState.ALLOWED,
        capacity_state=(
            ProviderQuotaCapacityState.UNLIMITED
            if unlimited
            else ProviderQuotaCapacityState.AVAILABLE
        ),
        unit=unit,
    )


@pytest.mark.parametrize(
    ("unit", "label"),
    [
        (ProviderQuotaUnit.AI_CREDITS, "AI credits"),
        (ProviderQuotaUnit.REQUESTS, "requests"),
        (ProviderQuotaUnit.TOKENS, "tokens"),
        (ProviderQuotaUnit.UNKNOWN, None),
    ],
)
def test_account_units_only_from_matching_observation(snapshot, unit, label):
    from custom_components.github_copilot.usage import Plan, Quota

    state = observation(unit)
    quota = Quota.from_snapshot(snapshot, Plan.from_observation(state))
    assert quota.unit == label
    assert quota.used == 75
    assert quota.remaining == 62.5
    assert quota.reset == datetime(2027, 2, 1, tzinfo=UTC)
    assert quota.unlimited is False
    assert "private" not in repr(quota)
    state.quota_id = "chat"
    assert Plan.from_observation(state) is None
    assert Quota.from_snapshot(snapshot, None).unit is None


@pytest.mark.parametrize("entitlement", [0, -1, 200])
def test_unlimited_flag_beats_entitlement_and_percentage(snapshot, entitlement):
    from custom_components.github_copilot.usage import Quota

    snapshot.is_unlimited_entitlement = True
    snapshot.entitlement_requests = entitlement
    snapshot.used_requests = 1711
    snapshot.remaining_percentage = 100
    quota = Quota.from_snapshot(snapshot, None)
    assert quota.unlimited is True
    assert quota.remaining is None
    assert quota.used == 1711


def test_unlimited_observation_and_no_included_allowance(snapshot):
    from custom_components.github_copilot.usage import Plan, Quota

    plan = Plan.from_observation(
        observation(ProviderQuotaUnit.AI_CREDITS, unlimited=True)
    )
    assert Quota.from_snapshot(snapshot, plan).remaining is None
    snapshot.entitlement_requests = 0
    quota = Quota.from_snapshot(snapshot, None)
    assert quota.unlimited is False
    assert quota.used == 75
    assert quota.remaining is None


@pytest.mark.parametrize("bad", [None, -1, True, "private", float("inf"), float("nan")])
def test_malformed_quota_fields(snapshot, bad):
    from custom_components.github_copilot.usage import Quota

    snapshot.used_requests = snapshot.remaining_percentage = bad
    snapshot.reset_date = bad
    quota = Quota.from_snapshot(snapshot, None)
    assert quota.used is quota.remaining is quota.reset is None
    assert Quota.from_snapshot(SimpleNamespace(), None).unlimited is None
    assert (
        Quota.from_snapshot(SimpleNamespace(remaining_percentage=50), None).remaining
        is None
    )


@pytest.fixture
def clock():
    return Mock(return_value=datetime(2027, 1, 15, tzinfo=UTC))


@pytest.fixture
async def monitor(snapshot, clock, monkeypatch):
    from custom_components.github_copilot import usage

    monkeypatch.setattr(usage, "async_dispatcher_send", Mock())
    monkeypatch.setattr(usage, "dt_util", SimpleNamespace(utcnow=clock))
    account = SimpleNamespace(
        get_quota=AsyncMock(
            return_value=AccountGetQuotaResult({"premium_interactions": snapshot})
        )
    )
    runtime = SimpleNamespace(
        entry=SimpleNamespace(entry_id="one"),
        hass=SimpleNamespace(loop=asyncio.get_running_loop(), is_stopping=False),
        credentials=SimpleNamespace(
            async_get_access_token=AsyncMock(return_value="synthetic")
        ),
        is_started=True,
        client=SimpleNamespace(rpc=SimpleNamespace(account=account)),
    )
    return usage.UsageMonitor(runtime), runtime, account


async def test_quota_renewal_and_plan_change(monitor, snapshot):
    tracker, runtime, account = monitor
    await tracker.async_refresh()
    request = account.get_quota.await_args.args[0]
    assert request.to_dict() == {"gitHubToken": "synthetic"}
    assert tracker.quota.unit is None
    tracker.on_event(
        SimpleNamespace(
            data=SessionQuotaObservationData(observation(ProviderQuotaUnit.REQUESTS))
        )
    )
    await asyncio.sleep(0)
    await tracker.async_refresh()
    old = tracker.quota
    assert old.unit == "requests"
    snapshot.used_requests = 0
    snapshot.remaining_percentage = 100
    snapshot.reset_date = "2027-03-01T00:00:00Z"
    await tracker.async_refresh()
    assert tracker.quota.unit is None
    assert tracker.quota.used == 0 and tracker.quota.remaining == 100
    assert tracker.quota.reset == datetime(2027, 3, 1, tzinfo=UTC)
    tracker.on_event(
        SimpleNamespace(
            data=SessionQuotaObservationData(observation(ProviderQuotaUnit.AI_CREDITS))
        )
    )
    await asyncio.sleep(0)
    snapshot.used_requests = 7
    await tracker.async_refresh()
    assert tracker.quota.unit == "AI credits" and tracker.quota.used == 7
    assert old.unit == "requests" and old.used == 75


@pytest.mark.parametrize(
    "unit", [ProviderQuotaUnit.REQUESTS, ProviderQuotaUnit.AI_CREDITS]
)
async def test_plan_reported_before_the_first_renewed_read_is_kept(
    monitor, snapshot, clock, unit
):
    from custom_components.github_copilot.usage import _UNITS

    tracker, _, _ = monitor

    async def report(reported):
        data = SessionQuotaObservationData(observation(reported))
        tracker.on_event(SimpleNamespace(data=data))
        await asyncio.sleep(0)

    await report(ProviderQuotaUnit.REQUESTS)
    await tracker.async_refresh()
    clock.return_value = datetime(2027, 2, 1, 0, 5, tzinfo=UTC)
    await report(unit)
    snapshot.reset_date = "2027-03-01"
    await tracker.async_refresh()
    assert tracker.quota.unit == _UNITS[unit]
    # That report belongs to this period only, so the next renewal discards it.
    snapshot.reset_date = "2027-04-01"
    await tracker.async_refresh()
    assert tracker.quota.unit is None


async def test_polling_stops_with_the_last_quota_sensor(monitor):
    tracker, runtime, account = monitor
    runtime.entry.async_create_background_task = lambda hass, coro, name: (
        asyncio.create_task(coro)
    )

    async def first_read():
        while tracker.quota is None:
            await asyncio.sleep(0)

    for _ in range(3):
        tracker.async_start()
    worker = tracker._worker
    await asyncio.wait_for(first_read(), 1)
    await tracker.async_release()
    await tracker.async_release()
    assert tracker._worker is worker and not worker.done()
    await tracker.async_release()
    assert worker.cancelled()
    assert tracker._worker is None and tracker.quota is None
    assert account.get_quota.await_count == 1
    # Enabling a sensor again reads at once.
    tracker.async_start()
    await asyncio.wait_for(first_read(), 1)
    assert account.get_quota.await_count == 2
    await tracker.async_stop()


async def test_unit_reported_during_or_after_a_read_is_applied_at_once(
    monitor, snapshot
):
    tracker, runtime, account = monitor
    reads = asyncio.Queue()
    gate = asyncio.Event()

    async def get_quota(*args, **kwargs):
        reads.put_nowait(None)
        await gate.wait()
        return AccountGetQuotaResult({"premium_interactions": snapshot})

    def report(unit):
        data = SessionQuotaObservationData(observation(unit))
        tracker.on_event(SimpleNamespace(data=data))

    async def unit_is(label):
        while tracker.quota is None or tracker.quota.unit != label:
            await asyncio.sleep(0)

    account.get_quota.side_effect = get_quota
    worker = asyncio.create_task(tracker._poll())
    try:
        await asyncio.wait_for(reads.get(), 1)
        report(ProviderQuotaUnit.REQUESTS)
        await asyncio.sleep(0)
        gate.set()
        await asyncio.wait_for(unit_is("requests"), 1)
        report(ProviderQuotaUnit.AI_CREDITS)
        await asyncio.wait_for(unit_is("AI credits"), 1)
        # An unchanged report must not cause another account request.
        count = account.get_quota.await_count
        report(ProviderQuotaUnit.AI_CREDITS)
        for _ in range(5):
            await asyncio.sleep(0)
        assert account.get_quota.await_count == count == 3
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.parametrize("reset", [None, "2027-02-01T00:00:07Z"])
async def test_missing_or_shifted_reset_time_is_not_a_renewal(monitor, snapshot, reset):
    tracker, _, _ = monitor
    data = SessionQuotaObservationData(observation(ProviderQuotaUnit.AI_CREDITS))
    tracker.on_event(SimpleNamespace(data=data))
    await asyncio.sleep(0)
    await tracker.async_refresh()
    snapshot.reset_date = reset
    await tracker.async_refresh()
    assert tracker.quota.unit == "AI credits"
    snapshot.reset_date = "2027-03-01"
    await tracker.async_refresh()
    assert tracker.quota.unit is None


@pytest.mark.parametrize("failure", ["missing", "stopped", "timeout", "error", "other"])
async def test_quota_failure_isolated(monitor, failure, monkeypatch, caplog):
    from custom_components.github_copilot import usage

    tracker, runtime, account = monitor
    await tracker.async_refresh()
    assert tracker.quota is not None
    runtime.credentials.async_get_access_token.reset_mock()
    if failure == "missing":
        del account.get_quota
    elif failure == "stopped":
        runtime.is_started = False
    elif failure == "timeout":

        async def hang(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(usage, "_QUOTA_TIMEOUT", 0)
        account.get_quota.side_effect = hang
    elif failure == "other":
        account.get_quota.return_value = AccountGetQuotaResult({"chat": None})
    else:
        account.get_quota.side_effect = RuntimeError("private synthetic")
    await asyncio.wait_for(tracker.async_refresh(), 1)
    assert tracker.quota is None
    assert "private" not in caplog.text and "synthetic" not in caplog.text
    if failure in ("missing", "stopped"):
        runtime.credentials.async_get_access_token.assert_not_awaited()


async def test_unlimited_observation_keeps_known_usage(monitor, snapshot):
    tracker, _, _ = monitor
    snapshot.is_unlimited_entitlement = True
    snapshot.entitlement_requests = 0
    snapshot.used_requests = 1711
    snapshot.remaining_percentage = 100
    await tracker.async_refresh()
    state = observation(ProviderQuotaUnit.UNKNOWN, unlimited=True)
    state.budget_metadata = ProviderQuotaBudgetMetadata(
        consumed=1711,
        entitlement=0,
        overage=0,
        overage_allowed_when_exhausted=True,
        remaining_percentage=100,
        unlimited=True,
        usage_allowed_when_exhausted=True,
        token_based_billing=True,
    )
    tracker.on_event(SimpleNamespace(data=SessionQuotaObservationData(state)))
    await asyncio.sleep(0)
    assert tracker.quota.used == 1711 and tracker.quota.remaining is None
    await tracker.async_refresh()
    assert tracker.quota.unit is None and tracker.quota.unlimited is True
    state.unit = ProviderQuotaUnit.AI_CREDITS
    tracker.on_event(SimpleNamespace(data=SessionQuotaObservationData(state)))
    await asyncio.sleep(0)
    await tracker.async_refresh()
    assert tracker.quota.used == 1711 and tracker.quota.unit == "AI credits"
    assert tracker.quota.remaining is None


async def test_late_quota_result_cannot_update_stopped_runtime(monitor, snapshot):
    tracker, runtime, account = monitor
    entered, finish = asyncio.Event(), asyncio.Event()

    async def get_quota(*args, **kwargs):
        entered.set()
        await finish.wait()
        return AccountGetQuotaResult({"premium_interactions": snapshot})

    account.get_quota.side_effect = get_quota
    refresh = asyncio.create_task(tracker.async_refresh())
    await asyncio.wait_for(entered.wait(), 1)
    runtime.is_started = False
    finish.set()
    await asyncio.wait_for(refresh, 1)
    assert tracker.quota is None
