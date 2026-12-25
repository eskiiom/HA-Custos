"""Événements reçus de Custos par webhook."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_WEBHOOK_SECRET, DOMAIN
from .coordinator import CustosConfigEntry
from .entity import CustosEntity, add_vehicle_entities
from .webhook import EVENT_TYPES, signal

PARALLEL_UPDATES = 0

ACTIVITY = EventEntityDescription(
    key="activity", translation_key="activity", event_types=EVENT_TYPES
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CustosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Crée l'entité de chaque véhicule, seulement si le webhook est activé."""
    if not entry.options.get(CONF_WEBHOOK_SECRET):
        registry = er.async_get(hass)
        for vehicle_id in entry.runtime_data.selected:
            unique_id = f"{entry.entry_id}_{vehicle_id}_{ACTIVITY.key}"
            if entity_id := registry.async_get_entity_id(
                Platform.EVENT, DOMAIN, unique_id
            ):
                registry.async_remove(entity_id)
        return

    add_vehicle_entities(
        entry,
        async_add_entities,
        lambda coordinator, vehicle_id: [
            CustosActivity(coordinator, vehicle_id, ACTIVITY)
        ],
    )


class CustosActivity(CustosEntity, EventEntity):
    """Dernière activité du véhicule dans Custos."""

    async def async_added_to_hass(self) -> None:
        """Écoute les webhooks du compte."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal(self.coordinator.config_entry), self._received
            )
        )

    @callback
    def _received(
        self, vehicle_id: str, event_type: str, attributes: dict[str, Any]
    ) -> None:
        if vehicle_id == self.vehicle_id:
            self._trigger_event(event_type, attributes)
            self.async_write_ha_state()
