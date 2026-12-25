"""Suivi des recharges à domicile et envoi à Custos."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import date, datetime, timedelta
import math
from typing import TYPE_CHECKING, Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfEnergy
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import (
    CustosAuthError,
    CustosConnectionError,
    CustosError,
    CustosForbiddenError,
    CustosNotFoundError,
    CustosRateLimitError,
    CustosRejectedError,
    CustosUncertainError,
)
from .charging import (
    CHARGE,
    ENTITY,
    FIXED,
    MIN_KWH,
    QUEUED,
    REFUSED,
    UNCONFIRMED,
    UNSURE,
    WAITING,
    Bucket,
    Charge,
    Ledger,
    Meter,
    in_periods,
    parse_periods,
    period_key,
)
from .const import (
    CONF_AUTOMATIC,
    CONF_CHARGING,
    CONF_ENERGY_ENTITY,
    CONF_GROUPING,
    CONF_OFF_PEAK_PERIODS,
    CONF_OFF_PEAK_PRICE,
    CONF_PEAK_PRICE,
    CONF_PRICE,
    CONF_PRICE_ENTITY,
    CONF_TARIFF,
    DOMAIN,
    LOGGER,
)

if TYPE_CHECKING:
    from .coordinator import CustosConfigEntry, CustosCoordinator

STORAGE_VERSION = 1
SAVE_DELAY = 30
TICK = timedelta(minutes=5)
RETRY_SECONDS = 1800
# États qui attendent une décision de l'utilisateur
TO_DECIDE = (WAITING, REFUSED, UNCONFIRMED)


def charging_signal(entry: CustosConfigEntry, vehicle_id: str) -> str:
    """Signal envoyé aux entités quand le suivi d'un véhicule change."""
    return f"{DOMAIN}_charging_{entry.entry_id}_{vehicle_id}"


def charging_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Fichier des recharges d'un compte."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.charging.{entry_id}", private=True)


def number(state: State | None) -> float | None:
    """Valeur numérique d'une entité, None si elle est indisponible."""
    try:
        value = float(state.state) if state else math.nan
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class VehicleCharging:
    """Suivi d'un véhicule."""

    def __init__(
        self,
        hass: HomeAssistant,
        vehicle_id: str,
        config: Mapping[str, Any],
        ledger: Ledger,
    ) -> None:
        """Reprend le suivi là où il s'était arrêté."""
        self._hass = hass
        self.vehicle_id = vehicle_id
        self.config = config
        self.ledger = ledger
        self.retry_at = 0.0
        self.lock = asyncio.Lock()
        self._periods = (
            parse_periods(config[CONF_OFF_PEAK_PERIODS])
            if CONF_OFF_PEAK_PERIODS in config
            else []
        )
        if ledger.meter is None or ledger.meter.entity != self.source:
            ledger.meter = Meter(self.source)
        # Regroupement modifié : la période en cours continue avec le nouveau
        bucket = ledger.bucket
        if bucket and bucket.group != config[CONF_GROUPING]:
            bucket.group = config[CONF_GROUPING]
            bucket.key = period_key(bucket.group, dt_util.now().date())

    @property
    def source(self) -> str:
        """Entité d'énergie choisie."""
        return self.config[CONF_ENERGY_ENTITY]

    def price(self, now: datetime) -> float | None:
        """Prix du kWh à cet instant ; le dernier connu si l'entité ne répond pas."""
        tariff = self.config[CONF_TARIFF]
        if tariff == FIXED:
            return self.config[CONF_PRICE]
        if tariff == ENTITY:
            price = number(self._hass.states.get(self.config[CONF_PRICE_ENTITY]))
            if price is not None and price >= 0:
                self.ledger.last_price = price
            return self.ledger.last_price
        off_peak = in_periods(self._periods, now)
        return self.config[CONF_OFF_PEAK_PRICE if off_peak else CONF_PEAK_PRICE]

    def read(self, state: State | None, now: datetime) -> None:
        """Prend en compte un relevé du compteur."""
        value = number(state)
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None
        if value is None or value < 0 or unit not in EnergyConverter.VALID_UNITS:
            return
        value = EnergyConverter.convert(value, unit, UnitOfEnergy.KILO_WATT_HOUR)
        if not (kwh := self.ledger.meter.read(value, now.timestamp())):
            return
        if self.ledger.bucket is None:
            group = self.config[CONF_GROUPING]
            self.ledger.bucket = Bucket(
                group=group,
                key=period_key(group, now.date()),
                start=now.timestamp(),
                last_day=now.date().isoformat(),
                active_at=now.timestamp(),
            )
        self.ledger.bucket.add(kwh, self.price(now), now)

    def roll(self, now: datetime) -> bool:
        """Transforme la période terminée en dépense."""
        bucket = self.ledger.bucket
        if bucket is None or not bucket.ended(now):
            return False
        if bucket.kwh < MIN_KWH:
            bucket.key = period_key(bucket.group, now.date())
            return False
        bucket.settle(self.price(now))
        if bucket.unpriced:
            # Aucun prix connu pour l'instant
            return False
        self.ledger.pending.append(
            Charge(
                date=bucket.expense_date(),
                kwh=round(bucket.kwh, 3),
                cost=round(bucket.cost, 2),
                note=self._note(bucket),
                status=QUEUED if self.config[CONF_AUTOMATIC] else WAITING,
            )
        )
        self.ledger.bucket = None
        return True

    def _note(self, bucket: Bucket) -> str:
        start = dt_util.as_local(dt_util.utc_from_timestamp(bucket.start))
        # À la minute : sert aussi à retrouver la dépense dans Custos
        begin = f"{self.day(start.date().isoformat())} {start:%H:%M}"
        end = self.day(bucket.last_day)
        if self._hass.config.language.startswith("fr"):
            if bucket.group == CHARGE:
                return f"Recharge à domicile, commencée le {begin} (Home Assistant)"
            return f"Recharges à domicile, du {begin} au {end} (Home Assistant)"
        if bucket.group == CHARGE:
            return f"Home charge, started {begin} (Home Assistant)"
        return f"Home charging, {begin} to {end} (Home Assistant)"

    def day(self, iso: str) -> str:
        """Date lisible dans la langue de Home Assistant."""
        if self._hass.config.language.startswith("fr"):
            return f"{date.fromisoformat(iso):%d/%m/%Y}"
        return iso


class ChargingTracker:
    """Suivi des recharges d'un compte Custos."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: CustosConfigEntry,
        coordinator: CustosCoordinator,
    ) -> None:
        """Prépare le suivi."""
        self._hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._store = charging_store(hass, entry.entry_id)
        self._ledgers: dict[str, Ledger] = {}
        self._unsubscribe: list[CALLBACK_TYPE] = []
        self.vehicles: dict[str, VehicleCharging] = {}

    async def async_load(self) -> None:
        """Relit les recharges enregistrées."""
        stored = await self._store.async_load() or {}
        self._ledgers = {vid: Ledger.from_dict(row) for vid, row in stored.items()}
        configs = self._entry.options.get(CONF_CHARGING, {})
        for vehicle_id in self._coordinator.selected:
            if config := configs.get(vehicle_id):
                ledger = self._ledgers.setdefault(vehicle_id, Ledger())
                self.vehicles[vehicle_id] = VehicleCharging(
                    self._hass, vehicle_id, config, ledger
                )
        # Suivi arrêté : à la reprise, ne pas compter ce qui a été consommé entre-temps
        for vehicle_id, ledger in self._ledgers.items():
            if vehicle_id not in self.vehicles:
                ledger.meter = None

    @callback
    def async_start(self) -> None:
        """Commence à suivre les compteurs."""
        for vehicle in self.vehicles.values():
            self._read(vehicle, self._hass.states.get(vehicle.source))
            self._update_issue(vehicle)
        if not self.vehicles:
            if self._ledgers:
                self._save_later()
            return
        self._unsubscribe = [
            async_track_state_change_event(
                self._hass, {v.source for v in self.vehicles.values()}, self._changed
            ),
            async_track_time_interval(self._hass, self._tick, TICK),
        ]

    async def async_stop(self) -> None:
        """Arrête le suivi et enregistre tout."""
        while self._unsubscribe:
            self._unsubscribe.pop()()
        for vehicle_id, vehicle in self.vehicles.items():
            # Laisse finir un envoi en cours, pour en garder le résultat
            async with vehicle.lock:
                pass
            ir.async_delete_issue(self._hass, DOMAIN, self._issue_id(vehicle_id))
        if self._ledgers:
            await self._store.async_save(self._data())

    def _data(self) -> dict[str, Any]:
        return {vid: ledger.as_dict() for vid, ledger in self._ledgers.items()}

    @callback
    def _save_later(self) -> None:
        self._store.async_delay_save(self._data, SAVE_DELAY)

    @callback
    def _changed(self, event: Event[EventStateChangedData]) -> None:
        for vehicle in self.vehicles.values():
            if vehicle.source == event.data["entity_id"]:
                self._read(vehicle, event.data["new_state"])

    @callback
    def _read(self, vehicle: VehicleCharging, state: State | None) -> None:
        now = dt_util.now()
        # D'abord : ce relevé appartient peut-être déjà à la période suivante
        if vehicle.roll(now):
            self._update_issue(vehicle)
        vehicle.read(state, now)
        self._save_later()
        self._notify(vehicle)

    @callback
    def _notify(self, vehicle: VehicleCharging) -> None:
        async_dispatcher_send(
            self._hass, charging_signal(self._entry, vehicle.vehicle_id)
        )

    async def _tick(self, _: datetime) -> None:
        """Ferme les périodes terminées et envoie ce qui doit l'être."""
        now = dt_util.now()
        for vehicle in self.vehicles.values():
            if vehicle.roll(now):
                self._save_later()
                self._update_issue(vehicle)
                self._notify(vehicle)
            if now.timestamp() >= vehicle.retry_at:
                await self._send(vehicle)

    async def async_send_now(self, vehicle_id: str) -> str | None:
        """Envoie tout ce qui attend, sur demande. Renvoie le motif d'un échec."""
        vehicle = self.vehicles[vehicle_id]
        for charge in vehicle.ledger.pending:
            if charge.status in TO_DECIDE:
                charge.status, charge.message = QUEUED, ""
        await self._send(vehicle)
        if not (pending := vehicle.ledger.pending):
            return None
        return next((c.message for c in pending if c.message), "")

    async def async_discard(self, vehicle_id: str) -> None:
        """Abandonne ce qui attend une décision."""
        vehicle = self.vehicles[vehicle_id]
        async with vehicle.lock:
            vehicle.ledger.pending = [
                c for c in vehicle.ledger.pending if c.status not in TO_DECIDE
            ]
            await self._store.async_save(self._data())
        self._update_issue(vehicle)
        self._notify(vehicle)

    async def _send(self, vehicle: VehicleCharging) -> None:
        """Envoie les dépenses prêtes, l'une après l'autre."""
        async with vehicle.lock:
            todo = [c for c in vehicle.ledger.pending if c.status in (QUEUED, UNSURE)]
            if not todo:
                return
            before = len(vehicle.ledger.pending)
            for charge in todo:
                if not await self._send_one(vehicle, charge):
                    vehicle.retry_at = dt_util.utcnow().timestamp() + RETRY_SECONDS
                    break
            sent = len(vehicle.ledger.pending) < before
            await self._store.async_save(self._data())
        self._update_issue(vehicle)
        self._notify(vehicle)
        if sent:
            await self._coordinator.async_request_refresh()

    async def _send_one(self, vehicle: VehicleCharging, charge: Charge) -> bool:
        """Envoie une dépense. Faux s'il faut réessayer plus tard."""
        client = self._coordinator.client
        try:
            if charge.status == UNSURE:
                data = self._coordinator.data.get(vehicle.vehicle_id)
                if data is None or not data.permissions.get("seeExpensesList"):
                    charge.status = UNCONFIRMED
                    return True
                if await self._recorded(vehicle.vehicle_id, charge):
                    vehicle.ledger.pending.remove(charge)
                    return True
            # Enregistré avant l'envoi : un arrêt brutal ne doit pas créer de doublon
            charge.status = UNSURE
            await self._store.async_save(self._data())
            await client.add_expense(_payload(vehicle.vehicle_id, charge))
        except CustosUncertainError as err:
            LOGGER.warning("Custos did not confirm a charging expense: %s", err)
            return False
        except CustosAuthError:
            # Refusée avant tout enregistrement
            charge.status = QUEUED
            self._entry.async_start_reauth(self._hass)
            return False
        except (CustosForbiddenError, CustosNotFoundError, CustosRejectedError) as err:
            charge.status, charge.message = REFUSED, str(err)
            return True
        except CustosConnectionError, CustosRateLimitError:
            charge.status = QUEUED
            return False
        except CustosError as err:
            LOGGER.warning("Unexpected answer to a charging expense: %s", err)
            return False
        vehicle.ledger.pending.remove(charge)
        return True

    async def _recorded(self, vehicle_id: str, charge: Charge) -> bool:
        """Cherche dans Custos une dépense envoyée sans réponse."""
        rows = await self._coordinator.client.charges(vehicle_id, charge.date)
        return any(row.get("note") == charge.note for row in rows)

    def _issue_id(self, vehicle_id: str) -> str:
        return f"charging_{self._entry.entry_id}_{vehicle_id}"

    def summary(self, vehicle_id: str) -> dict[str, str]:
        """Véhicule et recharges en attente d'une décision, pour l'affichage."""
        vehicle = self.vehicles[vehicle_id]
        data = self._coordinator.data.get(vehicle_id)
        info = data.vehicle if data else {}
        currency = info.get("devise") or "EUR"
        rows = [c for c in vehicle.ledger.pending if c.status in TO_DECIDE]
        return {
            "vehicle": f"{info.get('marque', '')} {info.get('modele', '')}".strip()
            or "Custos",
            "charges": "\n".join(
                f"- {vehicle.day(c.date)} : {c.kwh:.1f} kWh, {c.cost:.2f} {currency}"
                for c in rows
            ),
            "message": next((c.message for c in rows if c.message), ""),
        }

    @callback
    def _update_issue(self, vehicle: VehicleCharging) -> None:
        """Affiche ou retire la demande de validation dans Réparations."""
        issue_id = self._issue_id(vehicle.vehicle_id)
        states = {c.status for c in vehicle.ledger.pending}
        # Le cas le plus sérieux d'abord
        key = next((s for s in (UNCONFIRMED, REFUSED, WAITING) if s in states), None)
        if key is None:
            ir.async_delete_issue(self._hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            issue_id,
            data={
                "entry_id": self._entry.entry_id,
                "vehicle_id": vehicle.vehicle_id,
                "key": f"charging_{key}",
            },
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"charging_{key}",
            translation_placeholders=self.summary(vehicle.vehicle_id),
        )


def _payload(vehicle_id: str, charge: Charge) -> dict[str, Any]:
    """Dépense au format de Custos.

    Sans kilométrage : Custos en déduirait une consommation, fausse pour un total.
    """
    return {
        "vehicleId": vehicle_id,
        "category": "recharge",
        "date": charge.date,
        "montant": f"{charge.cost:.2f}",
        "energieKwh": f"{charge.kwh:.3f}",
        "prixParKwh": f"{charge.cost / charge.kwh:.4f}",
        "typeBorne": "domicile",
        "note": charge.note,
    }
