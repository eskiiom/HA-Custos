"""Entités, droits, pannes, diagnostics et traductions."""

from datetime import timedelta
import json
from pathlib import Path
import re

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed
import yaml

from custom_components.custos.binary_sensor import DESCRIPTION
from custom_components.custos.diagnostics import async_get_config_entry_diagnostics
from custom_components.custos.sensor import (
    CHARGING_COST,
    CHARGING_ENERGY,
    NEXT_SCHEDULE,
    PENDING_CHARGES,
    SENSORS,
)

from .conftest import (
    CAR,
    LOCAL,
    PUBLIC,
    SHARED,
    TOKEN,
    mock_custos,
    shared_vehicle,
    vehicle,
)

FOLDER = Path(__file__).parent.parent / "custom_components" / "custos"


@pytest.fixture(autouse=True)
def _today(freezer) -> None:
    freezer.move_to("2026-12-23 12:00:00+00:00")


async def setup(hass, entry) -> None:
    """Charge l'intégration."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def state_of(hass, entry, key: str, vehicle_id: str = CAR, domain: str = "sensor"):
    """État d'une entité d'après sa clé."""
    entity_id = er.async_get(hass).async_get_entity_id(
        domain, "custos", f"{entry.entry_id}_{vehicle_id}_{key}"
    )
    return hass.states.get(entity_id) if entity_id else None


async def test_owner_values(hass, aioclient_mock, entry) -> None:
    mock_custos(aioclient_mock)
    await setup(hass, entry)
    expected = {
        "mileage": ("50000", "km"),
        "expenses_month": ("87.4", "EUR"),
        "cost_month": ("152.04", "EUR"),
        "cost_year": ("1824.5", "EUR"),
        "energy_cost_year": ("900.5", "EUR"),
        "maintenance_cost_year": ("300", "EUR"),
        "insurance_cost_year": ("600", "EUR"),
        "finance_cost_year": ("0", "EUR"),
        "subscription_cost_year": ("24", "EUR"),
        "cost_per_km": ("0.182", "EUR/km"),
        "distance_year": ("10000", "km"),
        "fuel_year": ("400", "L"),
        "fuel_price": ("1.789", "EUR/L"),
        "charge_year": ("850.2", "kWh"),
        "charge_price": ("0.1812", "EUR/kWh"),
        "electric_consumption": ("21.3", "kWh/100km"),
        "next_schedule": ("Lavage", None),
        "next_schedule_date": ("2026-01-10", None),
        "schedules_overdue": ("1", "schedules"),
        "schedules_soon": ("0", "schedules"),
    }
    assert set(expected) == {d.key for d in (*SENSORS, NEXT_SCHEDULE)}
    for key, (value, unit) in expected.items():
        state = state_of(hass, entry, key)
        assert (state.state, state.attributes.get("unit_of_measurement")) == (
            value,
            unit,
        ), key

    assert (
        state_of(hass, entry, "schedule_overdue", domain="binary_sensor").state == "on"
    )
    attributes = state_of(hass, entry, "next_schedule").attributes
    assert attributes["status"] == "overdue"
    assert [s["label"] for s in attributes["schedules"]] == ["Lavage", "Oil change"]

    # Le mois civil est bien demandé, avec le jeton
    call = next(c for c in aioclient_mock.mock_calls if c[1].path.endswith("/expenses"))
    assert call[1].query["from"] == "2026-12-01"
    assert call[1].query["to"] == "2026-12-31"
    assert call[3]["Authorization"] == f"Bearer {TOKEN}"


async def test_anonymous_share_hides_amounts(hass, aioclient_mock, entry) -> None:
    mock_custos(aioclient_mock, vehicles=[shared_vehicle()])
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"vehicles": [SHARED]})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    prefix = f"{entry.entry_id}_{SHARED}_"
    assert {e.unique_id.removeprefix(prefix) for e in entities} == {
        "mileage",
        "distance_year",
        "charge_year",
    }


async def test_outage_and_recovery(hass, aioclient_mock, entry, freezer) -> None:
    mock_custos(aioclient_mock)
    await setup(hass, entry)

    async def refresh() -> None:
        freezer.tick(timedelta(minutes=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles", exc=TimeoutError())
    aioclient_mock.get(f"{PUBLIC}/api/v1/vehicles", exc=TimeoutError())
    await refresh()
    assert state_of(hass, entry, "mileage").state == "unavailable"

    # L'adresse publique prend le relais
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles", exc=TimeoutError())
    mock_custos(aioclient_mock, PUBLIC)
    await refresh()
    assert state_of(hass, entry, "mileage").state == "50000"

    # Véhicule archivé : indisponible, sans erreur
    aioclient_mock.clear_requests()
    mock_custos(aioclient_mock, vehicles=[])
    await refresh()
    assert state_of(hass, entry, "mileage").state == "unavailable"
    assert state_of(hass, entry, "cost_year").state == "unavailable"


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({"status": 401}, ConfigEntryState.SETUP_ERROR),
        ({"status": 429}, ConfigEntryState.SETUP_RETRY),
        ({"status": 500}, ConfigEntryState.SETUP_RETRY),
        ({"json": [{"id": CAR}]}, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_errors(hass, aioclient_mock, entry, answer, state) -> None:
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles", **answer)
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles/{CAR}/stats", json=[])
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles/{CAR}/schedules", json=[None])
    await setup(hass, entry)
    assert entry.state is state
    assert bool(hass.config_entries.flow.async_progress()) == (
        answer.get("status") == 401
    )


async def test_unload(hass, aioclient_mock, entry) -> None:
    mock_custos(aioclient_mock)
    await setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_diagnostics_are_anonymous(hass, aioclient_mock, entry) -> None:
    mock_custos(aioclient_mock)
    await setup(hass, entry)
    text = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    for secret in (
        TOKEN,
        entry.data["webhook_id"],
        "AA000AA",
        CAR,
        "custos.local",
        "1824.5",
        "20000.00",
        "Lavage",
    ):
        assert secret not in text


def test_translations_match() -> None:
    def keys(node, path=""):
        if not isinstance(node, dict):
            return {path}
        return {k for name, sub in node.items() for k in keys(sub, f"{path}.{name}")}

    french, english = (
        json.loads((FOLDER / "translations" / f"{lang}.json").read_text("utf-8"))
        for lang in ("fr", "en")
    )
    assert keys(french) == keys(english)
    assert set(french["entity"]["sensor"]) == {
        d.key
        for d in (
            *SENSORS,
            NEXT_SCHEDULE,
            CHARGING_ENERGY,
            CHARGING_COST,
            PENDING_CHARGES,
        )
    }
    assert set(french["entity"]["binary_sensor"]) == {DESCRIPTION.key}


async def test_example_dashboard(hass, aioclient_mock, entry) -> None:
    """Les entités et le modèle de l'exemple existent, en français."""
    hass.config.language = "fr"
    mock_custos(aioclient_mock, vehicles=[vehicle(marque="DS", modele="DS7 Crossback")])
    await setup(hass, entry)
    text = (FOLDER.parent.parent / "examples" / "dashboard.yaml").read_text("utf-8")
    used = set(re.findall(r"(?:binary_)?sensor\.[a-z0-9_]+", text))
    assert len(used) == 12
    assert not {entity_id for entity_id in used if hass.states.get(entity_id) is None}

    cards = yaml.safe_load(text)[0]["sections"][2]["cards"]
    result = Template(cards[-1]["content"], hass).async_render()
    lines = [line for line in result.splitlines() if line]
    assert lines == [
        "- 🔴 **Lavage** · 10/01/2026 · 60000 km",
        "- 🟢 **Vidange** · 15/06/2027 · 60000 km",
    ]
