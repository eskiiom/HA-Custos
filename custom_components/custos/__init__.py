"""Intégration Custos : suivi des dépenses de véhicules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.webhook import async_generate_id
from homeassistant.const import (
    CONF_TOKEN,
    CONF_URL,
    CONF_VERIFY_SSL,
    CONF_WEBHOOK_ID,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import CustosClient
from .const import CONF_FALLBACK_URL, DOMAIN
from .coordinator import CustosConfigEntry, CustosCoordinator
from .services import async_setup_services
from .webhook import async_setup_webhook

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.EVENT, Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Déclare les actions, communes à tous les comptes."""
    async_setup_services(hass)
    return True


def create_client(hass: HomeAssistant, data: Mapping[str, Any]) -> CustosClient:
    """Client pour les adresses et le jeton d'une configuration."""
    urls = [data[CONF_URL]]
    if fallback := data.get(CONF_FALLBACK_URL):
        urls.append(fallback)
    session = async_get_clientsession(hass, verify_ssl=data.get(CONF_VERIFY_SSL, True))
    return CustosClient(session, urls, data[CONF_TOKEN])


async def async_setup_entry(hass: HomeAssistant, entry: CustosConfigEntry) -> bool:
    """Connecte un compte Custos."""
    coordinator = CustosCoordinator(hass, entry, create_client(hass, entry.data))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Adresse de réception, propre à chaque compte et stable d'un démarrage à l'autre
    if CONF_WEBHOOK_ID not in entry.data:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_WEBHOOK_ID: async_generate_id()}
        )

    # Retire les appareils des véhicules décochés dans les options
    wanted = {(DOMAIN, f"{entry.entry_id}_{vid}") for vid in coordinator.selected}
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if not device.identifiers & wanted:
            registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_setup_webhook(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CustosConfigEntry) -> bool:
    """Déconnecte le compte."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
