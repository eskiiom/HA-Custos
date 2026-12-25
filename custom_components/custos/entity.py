"""Entité de base : un appareil par véhicule."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import CustosConfigEntry, CustosCoordinator, VehicleData
from .tracker import charging_signal


class CustosEntity(CoordinatorEntity[CustosCoordinator]):
    """Valeur d'un véhicule."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CustosCoordinator,
        vehicle_id: str,
        description: EntityDescription,
    ) -> None:
        """Rattache l'entité à son véhicule."""
        super().__init__(coordinator)
        self.entity_description = description
        self.vehicle_id = vehicle_id
        vehicle = coordinator.data[vehicle_id].vehicle
        # Identifiant propre à l'entrée : un véhicule partagé peut être suivi par
        # deux comptes, avec des droits différents
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{vehicle_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_{vehicle_id}")},
            entry_type=DeviceEntryType.SERVICE,
            name=f"{vehicle['marque']} {vehicle['modele']}",
            manufacturer=vehicle["marque"],
            model=" ".join(filter(None, (vehicle["modele"], vehicle.get("version")))),
            configuration_url=f"{coordinator.client.active_url}/vehicules/{vehicle_id}",
        )

    @property
    def available(self) -> bool:
        """Indisponible si le véhicule n'est plus visible (archivé, partage retiré)."""
        return super().available and self.vehicle_id in self.coordinator.data

    @property
    def vehicle_data(self) -> VehicleData:
        """Données du véhicule."""
        return self.coordinator.data[self.vehicle_id]


class ChargingEntity(CustosEntity):
    """Suivi des recharges : reste disponible quand Custos ne répond pas."""

    def __init__(
        self,
        coordinator: CustosCoordinator,
        vehicle_id: str,
        description: EntityDescription,
    ) -> None:
        """Rattache l'entité au suivi du véhicule."""
        super().__init__(coordinator, vehicle_id, description)
        self.charging = coordinator.charging.vehicles[vehicle_id]
        self.currency: str = self.vehicle_data.vehicle.get("devise") or "EUR"

    @property
    def available(self) -> bool:
        """Les données sont dans Home Assistant."""
        return True

    async def async_added_to_hass(self) -> None:
        """Écoute les changements du suivi."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                charging_signal(self.coordinator.config_entry, self.vehicle_id),
                self.async_write_ha_state,
            )
        )


def add_vehicle_entities(
    entry: CustosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[CustosCoordinator, str], Iterable[Entity]],
) -> None:
    """Crée les entités des véhicules présents, puis de ceux qui réapparaissent."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = set(coordinator.data) - known
        known.update(new)
        async_add_entities(
            entity for vehicle_id in new for entity in build(coordinator, vehicle_id)
        )

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))
