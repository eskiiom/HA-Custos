"""Constantes de l'intégration Custos."""

import logging

DOMAIN = "custos"
LOGGER = logging.getLogger(__package__)

CONF_FALLBACK_URL = "fallback_url"
CONF_VEHICLES = "vehicles"
CONF_WEBHOOK_SECRET = "webhook_secret"  # noqa: S105

# Suivi des recharges, par véhicule
CONF_CHARGING = "charging"
CONF_VEHICLE = "vehicle"
CONF_ENERGY_ENTITY = "energy_entity"
CONF_GROUPING = "grouping"
CONF_AUTOMATIC = "automatic"
CONF_TARIFF = "tariff"
CONF_PRICE = "price"
CONF_PEAK_PRICE = "peak_price"
CONF_OFF_PEAK_PRICE = "off_peak_price"
CONF_OFF_PEAK_PERIODS = "off_peak_periods"
CONF_PRICE_ENTITY = "price_entity"

# Minutes entre deux lectures de Custos
DEFAULT_SCAN_MINUTES = 30
MIN_SCAN_MINUTES = 5
MAX_SCAN_MINUTES = 1440
