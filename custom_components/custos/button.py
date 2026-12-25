"""Bouton d'envoi des recharges en attente."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import CustosConfigEntry
from .entity import ChargingEntity, add_vehicle_entities

PARALLEL_UPDATES = 1

SEND_CHARGES = ButtonEntityDescription(
    key="send_charges", translation_key="send_charges"
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CustosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Crée le bouton des véhicules dont les recharges sont suivies."""

    def build(coordinator, vehicle_id):
        if vehicle_id in coordinator.charging.vehicles:
            yield SendCharges(coordinator, vehicle_id, SEND_CHARGES)

    add_vehicle_entities(entry, async_add_entities, build)


class SendCharges(ChargingEntity, ButtonEntity):
    """Envoie à Custos toutes les recharges en attente."""

    @property
    def available(self) -> bool:
        """Utilisable seulement s'il y a quelque chose à envoyer."""
        return bool(self.charging.ledger.pending)

    async def async_press(self) -> None:
        """Valide et envoie."""
        error = await self.coordinator.charging.async_send_now(self.vehicle_id)
        if error is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="rejected" if error else "charging_postponed",
                translation_placeholders={"message": error},
            )
