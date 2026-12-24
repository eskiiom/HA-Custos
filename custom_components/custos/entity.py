"""Entité de base : un appareil par véhicule."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import CustosConfigEntry, CustosCoordinator, VehicleData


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
