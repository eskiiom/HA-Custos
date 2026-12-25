"""Capteurs Custos : récapitulatif par véhicule."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfEnergyDistance,
    UnitOfLength,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import CustosConfigEntry, VehicleData
from .entity import ChargingEntity, CustosEntity, add_vehicle_entities
from .schedules import OVERDUE, SOON

PARALLEL_UPDATES = 0


def _full_stats(data: VehicleData) -> bool:
    return data.permissions.get("statsLevel") == "full"


def _any_stats(data: VehicleData) -> bool:
    return data.permissions.get("statsLevel") in ("full", "aggregate")


def _sees_schedules(data: VehicleData) -> bool:
    # Un partage anonyme ne voit pas les échéances : ne pas afficher « 0 en retard »
    return bool(data.permissions.get("seeIdentity")) or _full_stats(data)


def _component(key: str) -> Callable[[VehicleData], float | None]:
    return lambda data: data.year.get("byComposante", {}).get(key)


def _conso(key: str) -> Callable[[VehicleData], Any]:
    return lambda data: data.year.get("conso", {}).get(key)


@dataclass(frozen=True, kw_only=True)
class CustosSensorDescription(SensorEntityDescription):
    """Capteur : valeur, condition de création, unité liée à la devise."""

    value: Callable[[VehicleData], float | int | str | date | None]
    exists: Callable[[VehicleData], bool] = lambda _: True
    # « {} » est remplacé par la devise du véhicule
    currency_unit: str | None = None
    monthly_reset: bool = False


def _money(
    key: str,
    value: Callable[[VehicleData], float | None],
    exists: Callable[[VehicleData], bool] = _full_stats,
    **kwargs: Any,
) -> CustosSensorDescription:
    return CustosSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.MONETARY,
        currency_unit="{}",
        suggested_display_precision=2,
        value=value,
        exists=exists,
        **kwargs,
    )


SENSORS: tuple[CustosSensorDescription, ...] = (
    CustosSensorDescription(
        key="mileage",
        translation_key="mileage",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=0,
        value=lambda data: data.mileage,
    ),
    _money(
        "expenses_month",
        lambda data: data.expenses_month,
        lambda data: bool(
            data.permissions.get("seeExpensesList")
            and data.permissions.get("seeAmounts")
        ),
        state_class=SensorStateClass.TOTAL,
        monthly_reset=True,
    ),
    _money("cost_month", lambda data: data.month.get("totalPeriode")),
    _money("cost_year", lambda data: data.year.get("totalPeriode")),
    _money("energy_cost_year", _component("energie")),
    _money("maintenance_cost_year", _component("entretien")),
    _money(
        "insurance_cost_year",
        _component("assurance"),
        lambda data: (
            _full_stats(data) and bool(data.permissions.get("seeInsuranceAmount"))
        ),
    ),
    _money(
        "finance_cost_year",
        _component("credit"),
        lambda data: _full_stats(data) and bool(data.permissions.get("seeFinance")),
    ),
    _money(
        "subscription_cost_year",
        _component("abonnement"),
        lambda data: _full_stats(data) and bool(data.permissions.get("seeFinance")),
    ),
    CustosSensorDescription(
        key="cost_per_km",
        translation_key="cost_per_km",
        state_class=SensorStateClass.MEASUREMENT,
        currency_unit="{}/km",
        suggested_display_precision=3,
        value=lambda data: data.year.get("coutParKm"),
        exists=_full_stats,
    ),
    CustosSensorDescription(
        key="distance_year",
        translation_key="distance_year",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=0,
        value=lambda data: data.year.get("kmParcourus"),
        exists=_any_stats,
    ),
    CustosSensorDescription(
        key="fuel_year",
        translation_key="fuel_year",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        suggested_display_precision=0,
        value=_conso("carburantL"),
        exists=lambda data: _any_stats(data) and data.burns_fuel,
    ),
    CustosSensorDescription(
        key="fuel_price",
        translation_key="fuel_price",
        state_class=SensorStateClass.MEASUREMENT,
        currency_unit="{}/L",
        suggested_display_precision=3,
        value=_conso("prixMoyenCarburantL"),
        exists=lambda data: _full_stats(data) and data.burns_fuel,
    ),
    CustosSensorDescription(
        key="charge_year",
        translation_key="charge_year",
        # Pas de state_class : total glissant, à ne pas compter dans le tableau Énergie
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=0,
        value=_conso("rechargeKwh"),
        exists=lambda data: _any_stats(data) and data.charges,
    ),
    CustosSensorDescription(
        key="charge_price",
        translation_key="charge_price",
        state_class=SensorStateClass.MEASUREMENT,
        currency_unit="{}/kWh",
        suggested_display_precision=4,
        value=_conso("prixMoyenKwh"),
        exists=lambda data: _full_stats(data) and data.charges,
    ),
    CustosSensorDescription(
        key="electric_consumption",
        translation_key="electric_consumption",
        device_class=SensorDeviceClass.ENERGY_DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergyDistance.KILO_WATT_HOUR_PER_100_KM,
        suggested_display_precision=1,
        value=lambda data: (_conso("electrique")(data) or {}).get("kwh100"),
        # Custos ne la calcule que pour les hybrides rechargeables
        exists=lambda data: _any_stats(data) and data.charges and data.burns_fuel,
    ),
    CustosSensorDescription(
        key="next_schedule_date",
        translation_key="next_schedule_date",
        device_class=SensorDeviceClass.DATE,
        value=lambda data: data.schedules[0].due_date if data.schedules else None,
        exists=_sees_schedules,
    ),
    CustosSensorDescription(
        key="schedules_overdue",
        translation_key="schedules_overdue",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda data: sum(s.status == OVERDUE for s in data.schedules),
        exists=_sees_schedules,
    ),
    CustosSensorDescription(
        key="schedules_soon",
        translation_key="schedules_soon",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda data: sum(s.status == SOON for s in data.schedules),
        exists=_sees_schedules,
    ),
)

NEXT_SCHEDULE = CustosSensorDescription(
    key="next_schedule",
    translation_key="next_schedule",
    value=lambda data: data.schedules[0].label[:255] if data.schedules else None,
    exists=_sees_schedules,
)

CHARGING_ENERGY = SensorEntityDescription(
    key="home_charging_energy",
    translation_key="home_charging_energy",
    device_class=SensorDeviceClass.ENERGY,
    state_class=SensorStateClass.TOTAL,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_display_precision=1,
)
CHARGING_COST = SensorEntityDescription(
    key="home_charging_cost",
    translation_key="home_charging_cost",
    device_class=SensorDeviceClass.MONETARY,
    state_class=SensorStateClass.TOTAL,
    suggested_display_precision=2,
)
PENDING_CHARGES = SensorEntityDescription(
    key="pending_charges", translation_key="pending_charges"
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CustosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Crée les capteurs autorisés par les droits du compte."""

    def build(coordinator, vehicle_id):
        data = coordinator.data[vehicle_id]
        for description in SENSORS:
            if description.exists(data):
                yield CustosSensor(coordinator, vehicle_id, description)
        if NEXT_SCHEDULE.exists(data):
            yield CustosNextSchedule(coordinator, vehicle_id, NEXT_SCHEDULE)
        if vehicle_id in coordinator.charging.vehicles:
            yield HomeChargingEnergy(coordinator, vehicle_id, CHARGING_ENERGY)
            yield HomeChargingCost(coordinator, vehicle_id, CHARGING_COST)
            yield PendingCharges(coordinator, vehicle_id, PENDING_CHARGES)

    add_vehicle_entities(entry, async_add_entities, build)


class CustosSensor(CustosEntity, SensorEntity):
    """Valeur lue ou calculée par Custos."""

    entity_description: CustosSensorDescription

    @property
    def native_value(self) -> float | int | str | date | None:
        """Valeur actuelle."""
        return self.entity_description.value(self.vehicle_data)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Unité, avec la devise du véhicule pour les montants."""
        if (unit := self.entity_description.currency_unit) is None:
            return self.entity_description.native_unit_of_measurement
        if not self.available:
            return None
        return unit.format(self.vehicle_data.vehicle.get("devise") or "EUR")

    @property
    def last_reset(self) -> datetime | None:
        """Début du mois pour les dépenses du mois."""
        if not self.entity_description.monthly_reset:
            return None
        return dt_util.start_of_local_day(dt_util.now().date().replace(day=1))


class CustosNextSchedule(CustosSensor):
    """Échéance la plus urgente, avec la liste complète en attribut."""

    _unrecorded_attributes = frozenset({"schedules"})

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Détail de l'échéance et liste des suivantes."""
        rows = [schedule.as_dict() for schedule in self.vehicle_data.schedules]
        first = (
            {k: v for k, v in rows[0].items() if k not in ("id", "label")}
            if rows
            else {}
        )
        return {**first, "schedules": rows}


class HomeChargingEnergy(ChargingEntity, SensorEntity):
    """Énergie de la période en cours, pas encore envoyée."""

    @property
    def native_value(self) -> float:
        """Total de la période."""
        bucket = self.charging.ledger.bucket
        return round(bucket.kwh, 3) if bucket else 0

    @property
    def last_reset(self) -> datetime | None:
        """Première consommation de la période."""
        bucket = self.charging.ledger.bucket
        return dt_util.utc_from_timestamp(bucket.start) if bucket else None


class HomeChargingCost(HomeChargingEnergy):
    """Coût de la période en cours."""

    @property
    def native_value(self) -> float:
        """Total de la période."""
        bucket = self.charging.ledger.bucket
        return round(bucket.cost, 2) if bucket else 0

    @property
    def native_unit_of_measurement(self) -> str:
        """Devise du véhicule."""
        return self.currency


class PendingCharges(ChargingEntity, SensorEntity):
    """Dépenses qui n'ont pas encore été enregistrées par Custos."""

    _unrecorded_attributes = frozenset({"charges"})

    @property
    def native_value(self) -> int:
        """Nombre de dépenses."""
        return len(self.charging.ledger.pending)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Détail."""
        return {
            "charges": [
                {
                    "date": charge.date,
                    "energy": charge.kwh,
                    "amount": charge.cost,
                    "status": charge.status,
                }
                for charge in self.charging.ledger.pending
            ]
        }
