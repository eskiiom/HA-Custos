"""Capteur binaire Custos : échéance en retard."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import CustosConfigEntry
from .entity import CustosEntity, add_vehicle_entities
from .schedules import OVERDUE
from .sensor import NEXT_SCHEDULE

PARALLEL_UPDATES = 0

DESCRIPTION = BinarySensorEntityDescription(
    key="schedule_overdue",
    translation_key="schedule_overdue",
    device_class=BinarySensorDeviceClass.PROBLEM,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CustosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Crée le capteur des véhicules dont les échéances sont visibles."""

    def build(coordinator, vehicle_id):
        if NEXT_SCHEDULE.exists(coordinator.data[vehicle_id]):
            yield CustosOverdue(coordinator, vehicle_id, DESCRIPTION)

    add_vehicle_entities(entry, async_add_entities, build)


class CustosOverdue(CustosEntity, BinarySensorEntity):
    """Actif si au moins une échéance est dépassée."""

    @property
    def is_on(self) -> bool:
        """Vrai en cas de retard."""
        return any(s.status == OVERDUE for s in self.vehicle_data.schedules)
