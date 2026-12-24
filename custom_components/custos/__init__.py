"""Intégration Custos : suivi des dépenses de véhicules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CustosClient
from .const import CONF_FALLBACK_URL, DOMAIN
from .coordinator import CustosConfigEntry, CustosCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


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

    # Retire les appareils des véhicules décochés dans les options
    wanted = {(DOMAIN, f"{entry.entry_id}_{vid}") for vid in coordinator.selected}
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if not device.identifiers & wanted:
            registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CustosConfigEntry) -> bool:
    """Déconnecte le compte."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
