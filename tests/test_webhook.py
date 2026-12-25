"""Webhooks : signature, événements, adresse affichée."""

import hashlib
import hmac
import json
import time

from homeassistant.core_config import async_process_ha_core_config
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
import pytest

from .conftest import CAR, SHARED, mock_custos
from .test_init import setup, state_of

SECRET = "whsec_test"
VEHICLE = {"id": CAR, "marque": "Exemple", "modele": "Berline", "immat": "AA000AA"}
EXPENSE = {
    "vehicle": VEHICLE,
    "expense": {
        "id": "e1",
        "date": "2026-12-23",
        "category": "carburant",
        "categoryLabel": "Carburant",
        "montant": 62.4,
        "devise": "EUR",
        "km": 50500,
        "lieu": "Station",
    },
}


def signed(event: str, data, delivery: str = "d1", secret: str = SECRET, age: int = 0):
    """Envoi signé comme le fait Custos."""
    body = json.dumps({"id": delivery, "event": event, "data": data})
    stamp = str(int(time.time()) - age)
    digest = hmac.new(secret.encode(), f"{stamp}.{body}".encode(), hashlib.sha256)
    return {
        "data": body,
        "headers": {
            "Content-Type": "application/json",
            "X-Custos-Timestamp": stamp,
            "X-Custos-Signature": f"sha256={digest.hexdigest()}",
        },
    }


@pytest.fixture
async def post(hass, aioclient_mock, entry, hass_client_no_auth):
    """Envoie à l'adresse du compte, webhook activé."""
    mock_custos(aioclient_mock)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "webhook_secret": SECRET}
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()

    async def _post(**kwargs) -> int:
        answer = await client.post(f"/api/webhook/{entry.data['webhook_id']}", **kwargs)
        await hass.async_block_till_done(wait_background_tasks=True)
        return answer.status

    return _post


@pytest.mark.parametrize(
    ("event", "data", "kind", "attributes"),
    [
        (
            "expense.created",
            EXPENSE,
            "expense_created",
            {"amount": 62.4, "currency": "EUR", "mileage": 50500, "place": "Station"},
        ),
        (
            "mileage.updated",
            {"vehicle": VEHICLE, "km": 50500, "previousKm": 50000},
            "mileage_updated",
            {"mileage": 50500, "previous_mileage": 50000},
        ),
        (
            "schedule.due",
            {
                "vehicle": VEHICLE,
                "schedule": {"id": "s1", "type": "vidange", "label": "Vidange"},
                "status": "overdue",
                "detail": "depuis 3 jours",
            },
            "schedule_overdue",
            {"schedule": "Vidange", "detail": "depuis 3 jours"},
        ),
    ],
)
async def test_events(
    hass, post, entry, aioclient_mock, event, data, kind, attributes
) -> None:
    before = aioclient_mock.call_count
    assert state_of(hass, entry, "activity", domain="event").state == "unknown"
    assert await post(**signed(event, data)) == 200
    state = state_of(hass, entry, "activity", domain="event")
    assert state.attributes["event_type"] == kind
    assert attributes.items() <= state.attributes.items()
    assert "AA000AA" not in str(state.attributes)
    # Les capteurs sont relus aussitôt
    assert aioclient_mock.call_count > before


async def test_replay_is_ignored(hass, post, entry) -> None:
    await post(**signed("expense.created", EXPENSE))
    first = state_of(hass, entry, "activity", domain="event").state
    assert await post(**signed("expense.created", EXPENSE)) == 200
    assert state_of(hass, entry, "activity", domain="event").state == first
    assert await post(**signed("expense.created", EXPENSE, delivery="d2")) == 200
    assert state_of(hass, entry, "activity", domain="event").state != first


@pytest.mark.parametrize(
    ("request_data", "status"),
    [
        ({"data": "{}"}, 401),
        (signed("expense.created", EXPENSE, secret="whsec_autre"), 401),
        (signed("expense.created", EXPENSE, age=900), 401),
        (signed("expense.created", {"vehicle": VEHICLE}), 400),
        (signed("expense.created", None), 400),
        (signed("ping", {"message": "essai"}), 200),
        (signed("autre.evenement", {"vehicle": VEHICLE}), 200),
        (
            signed("expense.created", {**EXPENSE, "vehicle": {"id": SHARED}}),
            200,
        ),
    ],
)
async def test_nothing_recorded(hass, post, entry, request_data, status) -> None:
    assert await post(**request_data) == status
    assert state_of(hass, entry, "activity", domain="event").state == "unknown"


async def test_altered_body(post) -> None:
    request = signed("expense.created", EXPENSE)
    request["data"] = request["data"].replace("62.4", "99.9")
    assert await post(**request) == 401
    request["headers"]["X-Custos-Signature"] = "sha256=é".encode().decode("latin-1")
    assert await post(**request) == 401


async def test_options_enable_then_disable(hass, aioclient_mock, entry) -> None:
    assert await async_setup_component(hass, "http", {})
    await async_process_ha_core_config(
        hass,
        {
            "internal_url": "http://192.0.2.9:8123",
            "external_url": "https://ha.example.org",
        },
    )
    mock_custos(aioclient_mock)
    await setup(hass, entry)
    webhook_id = entry.data["webhook_id"]
    assert state_of(hass, entry, "activity", domain="event") is None

    async def submit(**extra):
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        flow = await hass.config_entries.options.async_configure(
            flow["flow_id"], {"next_step_id": "general"}
        )
        assert flow["description_placeholders"]["urls"].splitlines() == [
            f"- `http://192.0.2.9:8123/api/webhook/{webhook_id}`",
            f"- `https://ha.example.org/api/webhook/{webhook_id}`",
        ]
        result = await hass.config_entries.options.async_configure(
            flow["flow_id"], {"vehicles": [CAR], "scan_interval": 30, **extra}
        )
        await hass.async_block_till_done()
        return result

    result = await submit(webhook_secret="abc")
    assert result["errors"] == {"webhook_secret": "invalid_secret"}
    result = await submit(webhook_secret=f" {SECRET} ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["webhook_secret"] == SECRET
    assert entry.data["webhook_id"] == webhook_id
    assert state_of(hass, entry, "activity", domain="event") is not None

    await submit()
    assert "webhook_secret" not in entry.options
    assert state_of(hass, entry, "activity", domain="event") is None
