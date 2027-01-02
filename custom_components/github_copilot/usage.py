"""Per-call usage and account quota for one Copilot config entry."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from copilot.session_events import (
    AiCreditsStatus,
    AssistantUsageData,
    ModelProviderKind,
    ProviderQuotaAcquisitionStatus,
    ProviderQuotaCapacityState,
    ProviderQuotaState,
    ProviderQuotaUnit,
    SessionEvent,
    SessionQuotaObservationData,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import DOMAIN

if TYPE_CHECKING:
    from copilot.rpc import AccountQuotaSnapshot, DecisionUsage

    from .runtime import CopilotRuntime

# SDK 2.0.14, copilot/_generated/rpc.py: TokenPriceUnit.NANO_AIU.
_NANO_AIU_PER_CREDIT = 1_000_000_000


def _quantity(value: object) -> int | float | None:
    """Accept only finite, non-negative measurements, not flags or strings."""
    if type(value) in (float, int) and 0 <= value <= 2**63 - 1:
        return value
    return None


def _tokens(value: object) -> int | None:
    return value if type(value) is int and _quantity(value) is not None else None


@dataclass(frozen=True, slots=True)
class Usage:
    """Reported increments only; cache and reasoning counts are not extra."""

    input_tokens: int | None
    output_tokens: int | None
    ai_credits: Decimal | None
    partial: bool

    @classmethod
    def from_call(cls, data: AssistantUsageData | DecisionUsage) -> Usage:
        """Keep an explicit zero distinct from absent or unavailable billing."""
        status = getattr(data, "ai_credits_status", None)
        billing = getattr(data, "copilot_usage", None)
        amount = _quantity(getattr(billing, "total_nano_aiu", None))
        credits = None
        if amount is not None and status != AiCreditsStatus.UNAVAILABLE:
            credits = Decimal(str(amount)) / _NANO_AIU_PER_CREDIT
        return cls(
            _tokens(data.input_tokens),
            _tokens(data.output_tokens),
            credits,
            status == AiCreditsStatus.PARTIAL,
        )


_PREMIUM = "premium_interactions"
_UNITS = {
    ProviderQuotaUnit.AI_CREDITS: "AI credits",
    ProviderQuotaUnit.REQUESTS: "requests",
    ProviderQuotaUnit.TOKENS: "tokens",
}


@dataclass(frozen=True, slots=True)
class Plan:
    """Only the plan hints, never balances from a pre-call admission event."""

    unit: str | None
    unlimited: bool

    @classmethod
    def from_observation(cls, state: ProviderQuotaState) -> Plan | None:
        """Do not transfer units from another quota, provider or failed read."""
        if (
            getattr(getattr(state, "provider", None), "kind", None)
            != ModelProviderKind.COPILOT
            or _PREMIUM
            not in (
                getattr(state, "quota_id", None),
                getattr(state, "compatibility_key", None),
            )
            or getattr(state, "acquisition_status", None)
            not in (None, ProviderQuotaAcquisitionStatus.SUCCEEDED)
        ):
            return None
        budget = getattr(state, "budget_metadata", None)
        unit = getattr(state, "unit", None)
        return cls(
            _UNITS.get(unit) if isinstance(unit, ProviderQuotaUnit) else None,
            getattr(state, "capacity_state", None)
            == ProviderQuotaCapacityState.UNLIMITED
            or getattr(budget, "unlimited", None) is True,
        )


def _reset_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not 10 <= len(value) <= 40:
        return None
    try:
        reset = datetime.fromisoformat(value)
    except ValueError:
        return None
    if len(value) == 10:
        return reset.replace(tzinfo=UTC)
    return reset if reset.tzinfo else None


@dataclass(frozen=True, slots=True)
class Quota:
    """Sanitized account snapshot, not a cumulative meter."""

    used: int | float | None
    remaining: int | float | None
    reset: datetime | None
    unit: str | None
    unlimited: bool | None

    @classmethod
    def from_snapshot(cls, snapshot: AccountQuotaSnapshot, plan: Plan | None) -> Quota:
        """The unlimited flag is authoritative even with a zero entitlement."""
        unlimited = getattr(snapshot, "is_unlimited_entitlement", None)
        if type(unlimited) is not bool:
            unlimited = None
        if plan and plan.unlimited:
            unlimited = True
        entitlement = _quantity(getattr(snapshot, "entitlement_requests", None))
        remaining = _quantity(getattr(snapshot, "remaining_percentage", None))
        if (
            unlimited is not False
            or not entitlement
            or remaining is None
            or remaining > 100
        ):
            remaining = None
        return cls(
            _quantity(getattr(snapshot, "used_requests", None)),
            remaining,
            _reset_time(getattr(snapshot, "reset_date", None)),
            plan.unit if plan else None,
            unlimited,
        )


_QUOTA_TIMEOUT = 15
_QUOTA_INTERVAL = 15 * 60
_RENEWAL_SHIFT = timedelta(days=1)


class UsageMonitor:
    """Own one entry's live event sink and single, optional quota worker."""

    def __init__(self, runtime: CopilotRuntime) -> None:
        self._runtime = runtime
        self.usage_signal = f"{DOMAIN}_usage_{runtime.entry.entry_id}"
        self.quota_signal = f"{DOMAIN}_quota_{runtime.entry.entry_id}"
        self.quota: Quota | None = None
        self._plan: Plan | None = None
        self._plan_seen: datetime | None = None
        self._reset: datetime | None = None
        self._worker: asyncio.Task[None] | None = None
        self._quota_sensors = 0
        self._plan_changed = asyncio.Event()

    def on_event(self, event: SessionEvent) -> None:
        """Collect live usage from all agents, never replayed session totals."""
        data = event.data
        if isinstance(data, AssistantUsageData):
            self._runtime.hass.loop.call_soon_threadsafe(
                self._publish, Usage.from_call(data)
            )
        elif isinstance(data, SessionQuotaObservationData):
            plan = Plan.from_observation(data.observation)
            if plan is not None:
                self._runtime.hass.loop.call_soon_threadsafe(self._set_plan, plan)

    def async_record(self, data: AssistantUsageData | DecisionUsage) -> None:
        """Send only sanitized per-call measurements to HA."""
        self._publish(Usage.from_call(data))

    def _publish(self, usage: Usage) -> None:
        if self._runtime.is_started:
            async_dispatcher_send(self._runtime.hass, self.usage_signal, usage)

    def _set_plan(self, plan: Plan) -> None:
        if not self._runtime.is_started:
            return
        # An unchanged plan is still news: it may be the new period's first report.
        self._plan_seen = dt_util.utcnow()
        if self._plan == plan:
            return
        self._plan = plan
        # Never relabel a previous reading with the new plan's unit. Read again.
        self._plan_changed.set()
        if (quota := self.quota) is None:
            return
        if quota.unit and quota.unit != plan.unit:
            self.quota = None
        elif plan.unlimited and not quota.unlimited:
            self.quota = replace(quota, unlimited=True, remaining=None)
        else:
            return
        async_dispatcher_send(self._runtime.hass, self.quota_signal)

    def async_start(self) -> None:
        """Add one quota sensor. The first starts the worker without blocking."""
        self._quota_sensors += 1
        if self._worker is None:
            runtime = self._runtime
            self._worker = runtime.entry.async_create_background_task(
                runtime.hass, self._poll(), f"{DOMAIN} account quota"
            )

    async def async_release(self) -> None:
        """Remove one quota sensor. Without any, nothing may poll the account."""
        self._quota_sensors -= 1
        if self._quota_sensors == 0:
            self.quota = None
            await self._async_stop_worker()

    async def _async_stop_worker(self) -> None:
        # Clear it first: a sensor added during the drain needs its own worker.
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def async_stop(self) -> None:
        """Called inside the runtime's shielded maintenance drain."""
        await self._async_stop_worker()
        self.quota = None
        self._plan = None
        self._plan_seen = None
        self._reset = None

    async def _poll(self) -> None:
        while not self._runtime.hass.is_stopping:
            self._plan_changed.clear()
            await self.async_refresh()
            with suppress(TimeoutError):
                async with asyncio.timeout(_QUOTA_INTERVAL):
                    await self._plan_changed.wait()

    async def async_refresh(self) -> None:
        """Fail closed on missing capability, invalid SDK data or credential errors."""
        runtime = self._runtime
        plan = self._plan
        try:
            async with asyncio.timeout(_QUOTA_TIMEOUT):
                snapshot = await self._read_snapshot()
            quota = None
            if snapshot is not None and runtime.is_started:
                if plan is not self._plan:
                    return  # The worker reads again with the new plan.
                quota = Quota.from_snapshot(snapshot, plan)
                # A new billing period may have a different unit or entitlement.
                # A missing date or a shifted time of day is not a renewal.
                # A plan reported since the old period ended is already current.
                if (reset := quota.reset) is not None:
                    if (
                        self._reset
                        and abs(reset - self._reset) >= _RENEWAL_SHIFT
                        and (self._plan_seen is None or self._plan_seen < self._reset)
                    ):
                        self._plan = None
                        quota = Quota.from_snapshot(snapshot, None)
                    self._reset = reset
        except Exception:
            # This experimental API is diagnostic only. Never surface raw errors,
            # start reauthentication, or alter model or quota Repairs here.
            quota = None
        self.quota = quota
        async_dispatcher_send(runtime.hass, self.quota_signal)

    async def _read_snapshot(self) -> AccountQuotaSnapshot | None:
        from copilot.rpc import AccountGetQuotaRequest

        runtime = self._runtime
        client = runtime.client
        if not runtime.is_started or client is None:
            return None
        get_quota = getattr(client.rpc.account, "get_quota", None)
        if not callable(get_quota):
            return None
        token = await runtime.credentials.async_get_access_token()
        if not token or not runtime.is_started or runtime.client is not client:
            return None
        result = await get_quota(
            AccountGetQuotaRequest(git_hub_token=token), timeout=_QUOTA_TIMEOUT
        )
        return result.quota_snapshots.get(_PREMIUM)
