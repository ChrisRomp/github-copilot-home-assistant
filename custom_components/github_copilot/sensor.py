"""Local Copilot usage counters and account quota diagnostics."""

from decimal import Decimal

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .usage import Usage, UsageMonitor

PARALLEL_UPDATES = 0

_COUNTERS = (
    SensorEntityDescription(key="input_tokens", native_unit_of_measurement="tokens"),
    SensorEntityDescription(key="output_tokens", native_unit_of_measurement="tokens"),
    SensorEntityDescription(
        key="ai_credits",
        native_unit_of_measurement="AI credits",
        suggested_display_precision=4,
    ),
)
_QUOTA = (
    # The account unit can change at renewal. Do not mix it in long-term statistics.
    SensorEntityDescription(key="used"),
    SensorEntityDescription(
        key="remaining",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(key="reset", device_class=SensorDeviceClass.TIMESTAMP),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create diagnostics without waiting for any network requests."""
    monitor = hass.data[DOMAIN][entry.entry_id].usage
    async_add_entities(
        [
            *(_UsageSensor(entry, monitor, description) for description in _COUNTERS),
            *(_QuotaSensor(entry, monitor, description) for description in _QUOTA),
        ]
    )


class _CopilotSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _prefix = ""

    def __init__(
        self,
        entry: ConfigEntry,
        monitor: UsageMonitor,
        description: SensorEntityDescription,
    ) -> None:
        self.entity_description = description
        self._monitor = monitor
        self._attr_translation_key = f"{self._prefix}{description.key}"
        self._attr_unique_id = f"{entry.entry_id}_{self._attr_translation_key}"


class _UsageSensor(_CopilotSensor, RestoreSensor):
    """Cumulative reported subtotal, unknown before the first measurement."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_value: int | Decimal | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (
            (last := await self.async_get_last_sensor_data()) is not None
            and last.native_unit_of_measurement == self.native_unit_of_measurement
            and type(last.native_value) in (int, Decimal)
            and Decimal(last.native_value).is_finite()
            and last.native_value >= 0
        ):
            self._attr_native_value = last.native_value
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._monitor.usage_signal, self._record
            )
        )

    @callback
    def _record(self, usage: Usage) -> None:
        key = self.entity_description.key
        amount = getattr(usage, key)
        if amount is not None:
            self._attr_native_value = (self._attr_native_value or 0) + amount
        if key == "ai_credits":
            status = "partial" if usage.partial else "reported"
            if amount is None:
                status = "unavailable"
            self._attr_extra_state_attributes = {"last_call_status": status}
        elif amount is None:
            return
        self.async_write_ha_state()


class _QuotaSensor(_CopilotSensor):
    """Current account values are snapshots and are never restored."""

    _prefix = "quota_"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._monitor.quota_signal, self._update_quota
            )
        )
        self._monitor.async_start()
        self._read_quota()

    async def async_will_remove_from_hass(self) -> None:
        await self._monitor.async_release()
        await super().async_will_remove_from_hass()

    @callback
    def _update_quota(self) -> None:
        self._read_quota()
        self.async_write_ha_state()

    def _read_quota(self) -> None:
        quota = self._monitor.quota
        key = self.entity_description.key
        self._attr_available = quota is not None
        self._attr_native_value = getattr(quota, key, None)
        if key == "used":
            self._attr_native_unit_of_measurement = quota.unit if quota else None
        if key != "reset":
            self._attr_extra_state_attributes = (
                {"unlimited": quota.unlimited}
                if quota and quota.unlimited is not None
                else None
            )
