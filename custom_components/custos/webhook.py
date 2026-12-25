"""Réception des webhooks signés de Custos."""

from __future__ import annotations

from collections import deque
import hashlib
import hmac
from http import HTTPStatus
import json
import time
from typing import Any

from aiohttp.web import Request, Response
from homeassistant.components import webhook
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.network import NoURLAvailableError

from .const import CONF_WEBHOOK_SECRET, DOMAIN, LOGGER
from .coordinator import CustosConfigEntry

# Écart d'horloge accepté, en secondes : au-delà, l'envoi a pu être rejoué
MAX_AGE = 300

EXPENSE_CREATED = "expense_created"
MILEAGE_UPDATED = "mileage_updated"
SCHEDULE_SOON = "schedule_soon"
SCHEDULE_OVERDUE = "schedule_overdue"
EVENT_TYPES = [EXPENSE_CREATED, MILEAGE_UPDATED, SCHEDULE_SOON, SCHEDULE_OVERDUE]


def signal(entry: CustosConfigEntry) -> str:
    """Signal interne qui relie la réception aux entités."""
    return f"{DOMAIN}_event_{entry.entry_id}"


@callback
def webhook_urls(hass: HomeAssistant, webhook_id: str) -> list[str]:
    """Adresses à donner à Custos : locale puis externe, selon la configuration de HA."""
    urls: list[str] = []
    for external in (False, True):
        try:
            url = webhook.async_generate_url(
                hass, webhook_id, allow_internal=not external, allow_external=external
            )
        except NoURLAvailableError:
            continue
        if url not in urls:
            urls.append(url)
    return urls or [webhook.async_generate_path(webhook_id)]


def valid_signature(secret: str, headers: Any, body: str) -> bool:
    """Vrai si l'envoi vient de Custos et date de moins de cinq minutes."""
    timestamp = headers.get("X-Custos-Timestamp", "")
    try:
        if abs(time.time() - int(timestamp)) > MAX_AGE:
            return False
    except ValueError:
        return False
    digest = hmac.new(
        secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256
    ).hexdigest()
    received = headers.get("X-Custos-Signature", "")
    return hmac.compare_digest(
        f"sha256={digest}".encode(), received.encode("utf-8", "replace")
    )


def parse_event(event: str, data: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Type et attributs de l'événement, None s'il est inconnu."""
    if event == "expense.created":
        expense = data["expense"]
        return EXPENSE_CREATED, {
            "date": expense["date"],
            "category": expense["category"],
            "category_label": expense.get("categoryLabel"),
            "amount": expense.get("montant"),
            "currency": expense.get("devise"),
            "mileage": expense.get("km"),
            "place": expense.get("lieu"),
        }
    if event == "mileage.updated":
        return MILEAGE_UPDATED, {
            "mileage": data["km"],
            "previous_mileage": data.get("previousKm"),
        }
    if event == "schedule.due":
        kind = SCHEDULE_OVERDUE if data["status"] == "overdue" else SCHEDULE_SOON
        return kind, {
            "schedule": data["schedule"]["label"],
            "schedule_id": data["schedule"]["id"],
            "detail": data.get("detail"),
        }
    return None


@callback
def async_setup_webhook(hass: HomeAssistant, entry: CustosConfigEntry) -> None:
    """Écoute Custos si le secret du webhook est renseigné."""
    secret = entry.options.get(CONF_WEBHOOK_SECRET)
    if not secret:
        return
    coordinator = entry.runtime_data
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    seen: deque[str] = deque(maxlen=100)

    async def handle(
        hass: HomeAssistant, webhook_id: str, request: Request
    ) -> Response:
        try:
            body = await request.text()
        except UnicodeDecodeError, LookupError:
            return Response(status=HTTPStatus.BAD_REQUEST)
        if not valid_signature(secret, request.headers, body):
            LOGGER.warning("Webhook ignored: wrong secret or clock difference")
            return Response(status=HTTPStatus.UNAUTHORIZED)
        try:
            message = json.loads(body)
            delivery, event, data = message["id"], message["event"], message["data"]
            if event == "ping" or delivery in seen:
                return Response(status=HTTPStatus.OK)
            vehicle_id = data["vehicle"]["id"]
            parsed = parse_event(event, data)
        except KeyError, TypeError, ValueError:
            LOGGER.warning("Webhook ignored: unexpected content")
            return Response(status=HTTPStatus.BAD_REQUEST)
        seen.append(delivery)
        if parsed is not None and vehicle_id in coordinator.selected:
            async_dispatcher_send(hass, signal(entry), vehicle_id, *parsed)
            # En tâche de fond : Custos n'attend la réponse que cinq secondes
            entry.async_create_background_task(
                hass, coordinator.async_request_refresh(), "custos webhook refresh"
            )
        return Response(status=HTTPStatus.OK)

    webhook.async_register(
        hass, DOMAIN, entry.title, webhook_id, handle, allowed_methods=["POST"]
    )
    entry.async_on_unload(lambda: webhook.async_unregister(hass, webhook_id))
