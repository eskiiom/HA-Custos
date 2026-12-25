"""Diagnostics, sans jeton, adresse, identité du véhicule ni montant."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CHARGING,
    CONF_FALLBACK_URL,
    CONF_VEHICLES,
    CONF_WEBHOOK_SECRET,
)
from .coordinator import CustosConfigEntry

TO_REDACT = {
    CONF_TOKEN, CONF_URL, CONF_FALLBACK_URL, CONF_VEHICLES,
    CONF_WEBHOOK_ID, CONF_WEBHOOK_SECRET,
    "id", "ownerId", "immat", "vin", "photoUrl", "label",
    "dateAchat", "dateRevente", "prixAchat", "prixCatalogue", "prixRevente",
    "byComposante", "precedent", "totalPeriode", "coutParKm", "rembourse",
}  # fmt: skip


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: CustosConfigEntry
) -> dict[str, Any]:
    """Contenu du fichier de diagnostics."""
    coordinator = entry.runtime_data
    return async_redact_data(
        {
            "data": dict(entry.data),
            "options": {
                **entry.options,
                # Sans les clés, qui identifient les véhicules
                CONF_CHARGING: list(entry.options.get(CONF_CHARGING, {}).values()),
            },
            "last_update_success": coordinator.last_update_success,
            "followed": [
                {
                    "vehicle": data.vehicle,
                    "year": data.year,
                    "month": data.month,
                    "schedules": [s.as_dict() for s in data.schedules],
                }
                for data in coordinator.data.values()
            ],
        },
        TO_REDACT,
    )
