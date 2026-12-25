"""Lecture périodique de Custos."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    CustosAuthError,
    CustosClient,
    CustosError,
    CustosForbiddenError,
    CustosNotFoundError,
    CustosRateLimitError,
)
from .const import CONF_VEHICLES, DEFAULT_SCAN_MINUTES, DOMAIN, LOGGER
from .schedules import Schedule, compute_schedules
from .tracker import ChargingTracker

type CustosConfigEntry = ConfigEntry[CustosCoordinator]


@dataclass(frozen=True, slots=True)
class VehicleData:
    """Tout ce qui est lu pour un véhicule."""

    vehicle: dict[str, Any]
    # Périodes glissantes : 12 mois et 1 mois
    year: dict[str, Any]
    month: dict[str, Any]
    # Dépenses saisies depuis le 1er du mois (None si non visibles)
    expenses_month: float | None
    schedules: list[Schedule]

    @property
    def mileage(self) -> int | None:
        """Kilométrage actuel, sinon celui de l'achat."""
        current = self.vehicle.get("kmActuel")
        return self.vehicle.get("kmAchat") if current is None else current

    @property
    def permissions(self) -> dict[str, Any]:
        """Droits du compte sur ce véhicule."""
        return self.vehicle.get("permissions") or {}

    @property
    def burns_fuel(self) -> bool:
        """Faux pour un véhicule tout électrique."""
        return self.vehicle.get("motorisation") != "electrique"

    @property
    def charges(self) -> bool:
        """Vrai si le véhicule se branche."""
        return not self.burns_fuel or bool(self.vehicle.get("rechargeable"))


class CustosCoordinator(DataUpdateCoordinator[dict[str, VehicleData]]):
    """Lit les véhicules choisis pour un compte Custos."""

    config_entry: CustosConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: CustosConfigEntry, client: CustosClient
    ) -> None:
        """Prépare la lecture."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                minutes=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_MINUTES)
            ),
        )
        self.client = client
        self.selected: list[str] = entry.options[CONF_VEHICLES]
        # Tous les véhicules du compte, pour l'écran d'options
        self.available: list[dict[str, Any]] = []
        self.charging = ChargingTracker(hass, entry, self)

    async def _async_update_data(self) -> dict[str, VehicleData]:
        self.client.prefer_primary()
        try:
            self.available = await self.client.vehicles()
            data = {}
            for vehicle in self.available:
                if vehicle["id"] not in self.selected:
                    continue
                try:
                    data[vehicle["id"]] = await self._read(vehicle)
                except CustosNotFoundError:
                    # Archivé entre les deux requêtes
                    continue
        except CustosAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CustosRateLimitError as err:
            raise UpdateFailed(str(err), retry_after=err.retry_after) from err
        except CustosError as err:
            raise UpdateFailed(f"Custos: {err}") from err
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise UpdateFailed(f"Unexpected answer from Custos: {err!r}") from err
        return data

    async def _read(self, vehicle: dict[str, Any]) -> VehicleData:
        vehicle_id = vehicle["id"]
        permissions = vehicle.get("permissions") or {}
        today = dt_util.now().date()

        year: dict[str, Any] = {}
        month: dict[str, Any] = {}
        if permissions.get("statsLevel") != "none":
            try:
                year = await self.client.stats(vehicle_id, "an")
                month = await self.client.stats(vehicle_id, "m1")
            except CustosForbiddenError:
                LOGGER.debug("Statistics not shared for vehicle %s", vehicle_id)

        expenses_month = None
        if permissions.get("seeExpensesList") and permissions.get("seeAmounts"):
            last_day = monthrange(today.year, today.month)[1]
            expenses_month = await self.client.expenses_total(
                vehicle_id,
                today.replace(day=1).isoformat(),
                today.replace(day=last_day).isoformat(),
            )

        try:
            rows = await self.client.schedules(vehicle_id)
        except CustosForbiddenError:
            rows = []

        mileage = vehicle.get("kmActuel")
        if mileage is None:
            mileage = vehicle.get("kmAchat")
        return VehicleData(
            vehicle=vehicle,
            year=year,
            month=month,
            expenses_month=expenses_month,
            schedules=compute_schedules(
                rows, mileage, today, self.hass.config.language
            ),
        )
