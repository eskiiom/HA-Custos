"""Constantes de l'intégration Custos."""

import logging

DOMAIN = "custos"
LOGGER = logging.getLogger(__package__)

CONF_FALLBACK_URL = "fallback_url"
CONF_VEHICLES = "vehicles"
CONF_WEBHOOK_SECRET = "webhook_secret"  # noqa: S105

# Minutes entre deux lectures de Custos
DEFAULT_SCAN_MINUTES = 30
MIN_SCAN_MINUTES = 5
MAX_SCAN_MINUTES = 1440
