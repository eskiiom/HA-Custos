"""Actions : saisir dans Custos depuis Home Assistant."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.util import dt as dt_util
import voluptuous as vol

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
from .const import DOMAIN
from .coordinator import CustosConfigEntry
from .schedules import schedule_names

FUEL = "carburant"
CHARGE = "recharge"
CATEGORIES = (
    FUEL,
    CHARGE,
    "revision",
    "ct",
    "pneus",
    "freins_usure",
    "reparation",
    "sinistre",
    "administratif",
    "accessoires",
    "lavage",
    "stationnement_peages",
    "amendes",
    "custom",
)

# Champs réservés à une catégorie
FUEL_FIELDS = ("volume", "price_per_liter", "full_tank")
CHARGE_FIELDS = ("energy", "price_per_kwh", "charging_place")


def _number(maximum: float, zero: bool = True) -> vol.All:
    return vol.All(vol.Coerce(float), vol.Range(min=0, max=maximum, min_included=zero))


def _text(maximum: int) -> vol.All:
    return vol.All(cv.string, vol.Length(max=maximum))


MILEAGE = vol.All(_number(9_999_999), vol.Coerce(int))

ADD_EXPENSE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required("category"): vol.In(CATEGORIES),
        vol.Optional("amount"): _number(9_999_999),
        vol.Optional("date"): cv.date,
        vol.Optional("mileage"): MILEAGE,
        vol.Optional("place"): _text(200),
        vol.Optional("note"): _text(2000),
        vol.Optional("work"): cv.boolean,
        # Limites des colonnes de Custos
        vol.Optional("volume"): _number(999, zero=False),
        vol.Optional("price_per_liter"): _number(100_000),
        vol.Optional("full_tank"): cv.boolean,
        vol.Optional("energy"): _number(9_999, zero=False),
        vol.Optional("price_per_kwh"): _number(100_000),
        vol.Optional("charging_place"): vol.In(("domicile", "publique")),
    }
)
UPDATE_MILEAGE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required("mileage"): MILEAGE,
        vol.Optional("allow_lower", default=False): cv.boolean,
    }
)
MARK_SCHEDULE_DONE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required("schedule"): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional("date"): cv.date,
        vol.Optional("mileage"): MILEAGE,
    }
)


def _invalid(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


def _failed(key: str, **placeholders: str) -> HomeAssistantError:
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


def _target(call: ServiceCall) -> tuple[CustosConfigEntry, str]:
    """Compte et véhicule de l'appareil choisi, si la saisie y est permise."""
    device = dr.async_get(call.hass).async_get(call.data[ATTR_DEVICE_ID])
    identifiers = device.identifiers if device else set()
    ours = next((item[1] for item in identifiers if item[0] == DOMAIN), None)
    if ours is None:
        raise _invalid("not_a_vehicle")
    entry_id, _, vehicle_id = ours.rpartition("_")
    entry = call.hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise _invalid("not_loaded")
    data = entry.runtime_data.data.get(vehicle_id)
    if data is None:
        raise _invalid("vehicle_unavailable")
    if data.permissions.get("canWrite") is False:
        raise _invalid("no_write_access")
    return entry, vehicle_id


async def _ask[T](
    hass: HomeAssistant, entry: CustosConfigEntry, request: Awaitable[T]
) -> T:
    """Attend la réponse de Custos et traduit ses erreurs."""
    try:
        return await request
    except CustosAuthError as err:
        entry.async_start_reauth(hass)
        raise _failed("invalid_auth") from err
    except (CustosForbiddenError, CustosNotFoundError, CustosRejectedError) as err:
        raise _invalid("rejected", message=str(err)) from err
    except CustosRateLimitError as err:
        raise _failed("rate_limited", seconds=str(err.retry_after)) from err
    except CustosUncertainError as err:
        raise _failed("uncertain") from err
    except CustosConnectionError as err:
        raise _failed("cannot_connect") from err
    except CustosError as err:
        raise _failed("unexpected", message=str(err)) from err


def _decimal(value: float, digits: int) -> str:
    return f"{value:.{digits}f}"


def _details(
    data: dict[str, Any], quantity_key: str, price_key: str
) -> tuple[float | None, float | None, float | None]:
    """Montant, quantité et prix unitaire ; le troisième se déduit des deux autres."""
    amount, quantity, price = (
        data.get("amount"),
        data.get(quantity_key),
        data.get(price_key),
    )
    if quantity is None:
        if price is not None:
            raise _invalid("quantity_missing", field=quantity_key)
    elif price is None and amount is not None:
        price = amount / quantity
    elif amount is None and price is not None:
        amount = quantity * price
    return amount, quantity, price


def _expense_payload(vehicle_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Dépense au format de Custos."""
    category = data["category"]
    for owner, fields in ((FUEL, FUEL_FIELDS), (CHARGE, CHARGE_FIELDS)):
        extra = [name for name in fields if name in data]
        if category != owner and extra:
            raise _invalid("wrong_category", field=extra[0], category=owner)

    payload: dict[str, Any] = {
        "vehicleId": vehicle_id,
        "category": category,
        "date": data.get("date", dt_util.now().date()).isoformat(),
    }
    amount = data.get("amount")
    if category == FUEL:
        amount, volume, price = _details(data, "volume", "price_per_liter")
        if volume is not None and price is not None:
            payload["volumeL"] = _decimal(volume, 3)
            payload["prixParL"] = _decimal(price, 4)
            payload["pleinComplet"] = data.get("full_tank", True)
    elif category == CHARGE:
        amount, energy, price = _details(data, "energy", "price_per_kwh")
        if energy is not None and price is not None:
            payload["energieKwh"] = _decimal(energy, 3)
            payload["prixParKwh"] = _decimal(price, 4)
            # Custos suppose une borne publique si le lieu n'est pas précisé
            payload["typeBorne"] = data.get("charging_place", "domicile")
    if amount is None:
        raise _invalid("amount_missing")
    payload["montant"] = _decimal(amount, 2)

    for name, target in (
        ("mileage", "km"),
        ("place", "prestataireOrLieu"),
        ("note", "note"),
        ("work", "travail"),
    ):
        if name in data:
            payload[target] = data[name]
    return payload


async def _add_expense(call: ServiceCall) -> ServiceResponse:
    """Ajoute une dépense."""
    entry, vehicle_id = _target(call)
    coordinator = entry.runtime_data
    payload = _expense_payload(vehicle_id, dict(call.data))
    created = await _ask(call.hass, entry, coordinator.client.add_expense(payload))
    await coordinator.async_request_refresh()
    return {"expense_id": created.get("id"), "amount": float(payload["montant"])}


async def _update_mileage(call: ServiceCall) -> None:
    """Met à jour le kilométrage, sans jamais reculer par accident."""
    entry, vehicle_id = _target(call)
    coordinator = entry.runtime_data
    # Valeur relue maintenant : celle des capteurs peut dater de la dernière lecture
    vehicles = await _ask(call.hass, entry, coordinator.client.vehicles())
    vehicle = next((v for v in vehicles if v["id"] == vehicle_id), None)
    if vehicle is None:
        raise _invalid("vehicle_unavailable")
    mileage, current = call.data["mileage"], vehicle.get("kmActuel")
    known = vehicle.get("kmAchat") if current is None else current
    if known is not None and mileage < known and not call.data["allow_lower"]:
        raise _invalid("mileage_lower", mileage=str(mileage), current=str(known))
    if mileage != current:
        await _ask(
            call.hass, entry, coordinator.client.update_mileage(vehicle_id, mileage)
        )
        await coordinator.async_request_refresh()


async def _mark_schedule_done(call: ServiceCall) -> None:
    """Marque une échéance comme faite, d'après son nom ou son identifiant."""
    entry, vehicle_id = _target(call)
    coordinator = entry.runtime_data
    rows = await _ask(call.hass, entry, coordinator.client.schedules(vehicle_id))
    wanted = call.data["schedule"].strip().casefold()
    found = [
        row
        for row in rows
        if wanted == row["id"].casefold()
        or wanted in {name.casefold() for name in schedule_names(row)}
    ]
    if not found:
        names = ", ".join(schedule_names(row)[0] for row in rows)
        raise _invalid("schedule_unknown", names=names or "-")
    if len(found) > 1:
        raise _invalid("schedule_ambiguous", ids=", ".join(r["id"] for r in found))

    payload = {"dateReelle": call.data.get("date", dt_util.now().date()).isoformat()}
    if "mileage" in call.data:
        payload["kmReel"] = call.data["mileage"]
    await _ask(
        call.hass,
        entry,
        coordinator.client.mark_schedule_done(vehicle_id, found[0]["id"], payload),
    )
    await coordinator.async_request_refresh()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Déclare les actions."""
    hass.services.async_register(
        DOMAIN,
        "add_expense",
        _add_expense,
        ADD_EXPENSE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "update_mileage", _update_mileage, UPDATE_MILEAGE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "mark_schedule_done", _mark_schedule_done, MARK_SCHEDULE_DONE_SCHEMA
    )
