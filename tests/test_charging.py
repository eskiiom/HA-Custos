"""Recharges : compteur, tarif, regroupement, envoi et validation."""

from datetime import datetime, timedelta
import json

import aiohttp
from homeassistant.components.repairs import DOMAIN as REPAIRS
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.custos.charging import Meter, in_periods, parse_periods
from custom_components.custos.const import DOMAIN
from custom_components.custos.diagnostics import async_get_config_entry_diagnostics

from .conftest import CAR, LOCAL, OWNER_RIGHTS, PUBLIC, mock_custos, vehicle
from .test_init import setup, state_of
from .test_services import EXPENSES, sent

METER = "sensor.prise"
KWH = {"unit_of_measurement": "kWh", "device_class": "energy"}
CONFIG = {
    "energy_entity": METER,
    "grouping": "month",
    "automatic": True,
    "tariff": "fixed",
    "price": 0.2,
}
PEAK = {
    "tariff": "peak",
    "peak_price": 0.3,
    "off_peak_price": 0.1,
    "off_peak_periods": "22:30-06:30",
}


# --- Calculs -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("readings", "expected"),
    [
        # Premier relevé : point de départ, rien n'est compté
        ([(0, 1000)], 0),
        ([(0, 1000), (1, 1005), (2, 1009.5)], 9.5),
        # Compteur de session remis à zéro entre deux recharges
        ([(0, 8), (10, 0), (11, 6)], 6),
        ([(0, 8), (10, 3)], 3),
        # Trou de mesure : zéro, puis retour au niveau d'avant
        ([(0, 1234), (0.02, 0), (0.04, 1234)], 0),
        ([(0, 1234), (1, 0), (100, 1236)], 2),
        # Léger recul, puis reprise
        ([(0, 1000), (1, 999.9), (2, 1001)], 1),
        # Valeur répétée avant un relevé horaire : le délai part du dernier changement
        ([(0, 10), (0.99, 10), (1, 17)], 7),
        # Saut impossible, puis mesures normales
        ([(0, 10), (0.02, 5000), (1, 5002)], 2),
        # Home Assistant arrêté pendant une recharge de nuit
        ([(0, 100), (9, 130)], 30),
    ],
)
def test_meter(readings, expected) -> None:
    meter = Meter(METER)
    total = sum(meter.read(value, hour * 3600) for hour, value in readings)
    assert total == pytest.approx(expected)


@pytest.mark.parametrize(
    ("text", "inside", "outside"),
    [
        ("22:30-06:30", ["22:30", "23:59", "00:00", "06:29"], ["06:30", "22:29"]),
        ("1h30-7h, 12:30 – 14:00", ["01:30", "13:00"], ["07:00", "12:29"]),
        ("22:00-24:00", ["23:59"], ["00:00", "21:59"]),
    ],
)
def test_periods(text, inside, outside) -> None:
    periods = parse_periods(text)
    for hours, expected in ((inside, True), (outside, False)):
        for hour in hours:
            now = datetime.strptime(hour, "%H:%M")
            assert in_periods(periods, now) is expected, hour


@pytest.mark.parametrize("text", ["", "22:30", "22:30-22:30", "25:00-6:00", "a-b"])
def test_invalid_periods(text) -> None:
    with pytest.raises(ValueError):
        parse_periods(text)


# --- Suivi -------------------------------------------------------------------


@pytest.fixture
async def start(hass, aioclient_mock, entry, freezer):
    """Démarre le suivi le 20 décembre à midi, heure de Paris."""
    await hass.config.async_set_time_zone("Europe/Paris")
    hass.config.language = "fr"
    freezer.move_to("2026-12-20 11:00:00+00:00")

    async def _start(value: float | None = 100, rights=None, **config):
        mock_custos(
            aioclient_mock, vehicles=[vehicle(permissions=rights or OWNER_RIGHTS)]
        )
        if value is not None:
            hass.states.async_set(METER, value, KWH)
        entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "charging": {CAR: {**CONFIG, **config}}}
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return _start


@pytest.fixture
def at(hass, freezer):
    """Avance jusqu'à une heure de Paris, puis relève éventuellement le compteur."""

    async def _at(when: str, value: float | None = None):
        moment = dt_util.as_utc(
            datetime.fromisoformat(when).replace(tzinfo=dt_util.get_default_time_zone())
        )
        freezer.move_to(moment)
        if value is not None:
            hass.states.async_set(METER, value, KWH)
        else:
            async_fire_time_changed(hass, moment)
        await hass.async_block_till_done(wait_background_tasks=True)

    return _at


def issue(hass, entry):
    """Demande affichée dans Réparations."""
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"charging_{entry.entry_id}_{CAR}"
    )


def pending(hass, entry) -> list[str]:
    """États des recharges en attente."""
    rows = state_of(hass, entry, "pending_charges").attributes["charges"]
    return [row["status"] for row in rows]


async def test_one_expense_per_month(hass, aioclient_mock, entry, start, at) -> None:
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await start()
    await at("2026-12-21T10:00", 110)
    await at("2026-12-28T10:00", 125.5)
    assert float(state_of(hass, entry, "home_charging_energy").state) == 25.5
    cost = state_of(hass, entry, "home_charging_cost")
    assert float(cost.state) == 5.1
    assert cost.attributes["unit_of_measurement"] == "EUR"
    await at("2026-12-31T23:58")
    assert sent(aioclient_mock) == []

    # Recharge à cheval sur minuit : chaque mois garde sa part
    await at("2026-12-31T23:59", 126.5)
    await at("2027-01-01T00:30", 130.5)
    await at("2027-01-01T00:36")
    assert sent(aioclient_mock) == [
        {
            "vehicleId": CAR,
            "category": "recharge",
            "date": "2026-12-31",
            "montant": "5.30",
            "energieKwh": "26.500",
            "prixParKwh": "0.2000",
            "typeBorne": "domicile",
            "note": "Recharges à domicile, du 21/12/2026 10:00 au 31/12/2026"
            " (Home Assistant)",
        }
    ]
    assert float(state_of(hass, entry, "home_charging_energy").state) == 4
    assert pending(hass, entry) == []
    # Rien n'est renvoyé ensuite
    await at("2027-01-02T12:00")
    assert len(sent(aioclient_mock)) == 1


async def test_peak_hours(hass, entry, start, at) -> None:
    await start(**PEAK)
    await at("2026-12-20T22:00", 110)
    await at("2026-12-20T23:00", 115)
    await at("2026-12-21T06:00", 125)
    await at("2026-12-21T07:00", 126)
    # 11 kWh en heures pleines, 15 en heures creuses
    assert float(state_of(hass, entry, "home_charging_cost").state) == 4.8


async def test_price_entity(hass, entry, start, at) -> None:
    await start(tariff="entity", price_entity="sensor.prix")
    # Sans prix, l'énergie est gardée et chiffrée dès que possible
    await at("2026-12-20T20:00", 110)
    assert float(state_of(hass, entry, "home_charging_cost").state) == 0
    hass.states.async_set("sensor.prix", 0.25)
    await at("2026-12-20T21:00", 114)
    assert float(state_of(hass, entry, "home_charging_cost").state) == 3.5
    # Prix momentanément indisponible : le dernier connu sert
    hass.states.async_set("sensor.prix", "unavailable")
    await at("2026-12-20T22:00", 118)
    assert float(state_of(hass, entry, "home_charging_cost").state) == 4.5


async def test_week(aioclient_mock, start, at) -> None:
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await start(grouping="week")
    # Lundi 21 au dimanche 27 décembre
    await at("2026-12-22T10:00", 110)
    await at("2026-12-28T00:10")
    assert [row["date"] for row in sent(aioclient_mock)] == ["2026-12-27"]


async def test_each_charge(aioclient_mock, start, at) -> None:
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await start(grouping="charge")
    await at("2026-12-20T22:00", 105)
    await at("2026-12-20T23:00", 110)
    await at("2026-12-21T00:55")
    assert sent(aioclient_mock) == []
    await at("2026-12-21T01:05")
    # La veille de la borne ne crée pas de dépense
    await at("2026-12-21T06:00", 110.1)
    await at("2026-12-21T12:00", 110.2)
    await at("2026-12-21T18:00")
    assert [(r["date"], r["energieKwh"]) for r in sent(aioclient_mock)] == [
        ("2026-12-20", "10.000")
    ]


async def test_standby_only_month_is_carried_over(aioclient_mock, start, at) -> None:
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await start()
    await at("2026-12-25T10:00", 100.3)
    await at("2027-01-01T00:10")
    assert sent(aioclient_mock) == []
    await at("2027-01-10T10:00", 110.3)
    await at("2027-02-01T00:10")
    assert [(r["date"], r["energieKwh"]) for r in sent(aioclient_mock)] == [
        ("2027-01-31", "10.300")
    ]


async def test_units_and_bad_states(hass, entry, start, at) -> None:
    await start()
    for value in ("unavailable", "unknown", "nan", "-5"):
        await at("2026-12-20T13:00", value)
    hass.states.async_set(METER, 104_000, {"unit_of_measurement": "Wh"})
    await hass.async_block_till_done()
    assert float(state_of(hass, entry, "home_charging_energy").state) == 4
    hass.states.async_set(METER, 9999, {"unit_of_measurement": "W"})
    await hass.async_block_till_done()
    assert float(state_of(hass, entry, "home_charging_energy").state) == 4


async def test_restart_keeps_everything(
    hass, aioclient_mock, entry, start, at, hass_storage
) -> None:
    await start(automatic=False)
    await at("2026-12-21T10:00", 110)
    await at("2027-01-01T00:10")
    await at("2027-01-05T10:00", 112)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert issue(hass, entry) is None
    # Au format du fichier réel
    stored = hass_storage[f"custos.charging.{entry.entry_id}"]
    hass_storage[f"custos.charging.{entry.entry_id}"] = json.loads(json.dumps(stored))

    await at("2027-01-05T11:00", 115)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(state_of(hass, entry, "home_charging_energy").state) == 5
    assert pending(hass, entry) == ["waiting"]
    assert issue(hass, entry) is not None

    await hass.config_entries.async_remove(entry.entry_id)
    assert f"custos.charging.{entry.entry_id}" not in hass_storage


async def test_paused_tracking_counts_nothing(hass, entry, start, at) -> None:
    await start()
    await at("2026-12-20T14:00", 110)
    options = dict(entry.options)
    hass.config_entries.async_update_entry(
        entry, options={k: v for k, v in options.items() if k != "charging"}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    # Ses entités disparaissent
    assert state_of(hass, entry, "home_charging_energy") is None
    assert state_of(hass, entry, "send_charges", domain="button") is None

    await at("2026-12-21T14:00", 150)
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await at("2026-12-21T15:00", 152)
    assert float(state_of(hass, entry, "home_charging_energy").state) == 12


# --- Envoi -------------------------------------------------------------------


async def to_january(at) -> None:
    """Recharge en décembre, puis changement de mois."""
    await at("2026-12-21T10:00", 110)
    await at("2027-01-01T00:10")


async def test_offline_then_sent(hass, aioclient_mock, entry, start, at) -> None:
    await start()
    down = aiohttp.ConnectionTimeoutError()
    for base in (LOCAL, PUBLIC):
        aioclient_mock.post(f"{base}/api/v1/expenses", exc=down)
    await to_january(at)
    assert pending(hass, entry) == ["queued"]
    assert issue(hass, entry) is None
    tried = len(sent(aioclient_mock))
    # Pas de nouvel essai avant une demi-heure
    await at("2027-01-01T00:20")
    assert len(sent(aioclient_mock)) == tried

    aioclient_mock.clear_requests()
    mock_custos(aioclient_mock)
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await at("2027-01-01T00:50")
    assert len(sent(aioclient_mock)) == 1
    assert pending(hass, entry) == []


@pytest.mark.parametrize("recorded", [True, False])
async def test_lost_answer_never_duplicates(
    hass, aioclient_mock, entry, start, at, recorded
) -> None:
    await start()
    aioclient_mock.post(EXPENSES, exc=TimeoutError())
    await to_january(at)
    assert pending(hass, entry) == ["unsure"]
    [lost] = sent(aioclient_mock)

    # Custos répond de nouveau : la dépense y est cherchée avant tout renvoi
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{EXPENSES}?vehicleIds={CAR}&categories=recharge"
        "&from=2026-12-31&to=2026-12-31&limit=200",
        json={"expenses": [{"note": None}, *([lost] if recorded else [])]},
    )
    mock_custos(aioclient_mock)
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await at("2027-01-01T00:50")
    assert sent(aioclient_mock) == ([] if recorded else [lost])
    assert pending(hass, entry) == []


async def test_lost_answer_without_reading_rights(
    hass, aioclient_mock, entry, start, at
) -> None:
    await start(rights={**OWNER_RIGHTS, "seeExpensesList": False})
    aioclient_mock.post(EXPENSES, exc=TimeoutError())
    await to_january(at)
    await at("2027-01-01T00:50")
    # Impossible de vérifier : c'est à l'utilisateur de décider
    assert len(sent(aioclient_mock)) == 1
    assert pending(hass, entry) == ["unconfirmed"]
    assert issue(hass, entry).translation_key == "charging_unconfirmed"


async def test_refused(hass, aioclient_mock, entry, start, at) -> None:
    await start()
    aioclient_mock.post(EXPENSES, status=403, json={"error": "Lecture seule"})
    await to_january(at)
    await at("2027-01-01T02:00")
    assert len(sent(aioclient_mock)) == 1
    found = issue(hass, entry)
    assert found.translation_key == "charging_refused"
    assert found.translation_placeholders["message"] == "Lecture seule"

    button = er.async_get(hass).async_get_entity_id(
        "button", DOMAIN, f"{entry.entry_id}_{CAR}_send_charges"
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
    aioclient_mock.clear_requests()
    mock_custos(aioclient_mock)
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )
    assert len(sent(aioclient_mock)) == 1
    assert issue(hass, entry) is None
    assert hass.states.get(button).state == "unavailable"


# --- Validation --------------------------------------------------------------


@pytest.mark.parametrize("choice", ["send", "discard", "refused", "offline"])
async def test_review(
    hass,
    aioclient_mock,
    entry,
    start,
    at,
    hass_client,
    hass_access_token,
    hass_admin_user,
    choice,
) -> None:
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, REPAIRS, {})
    await start(automatic=False)
    aioclient_mock.post(
        EXPENSES,
        **{
            "refused": {"status": 400, "json": {"error": "Non"}},
            "offline": {"exc": TimeoutError()},
        }.get(choice, {"status": 201, "json": {"id": "e1"}}),
    )
    await to_january(at)
    assert sent(aioclient_mock) == []
    found = issue(hass, entry)
    assert found.translation_key == "charging_waiting"
    assert found.translation_placeholders["charges"] == (
        "- 31/12/2026 : 10.0 kWh, 2.00 EUR"
    )

    # Le jeton de la fixture date d'avant le changement de mois
    [refresh] = hass_admin_user.refresh_tokens.values()
    client = await hass_client(hass.auth.async_create_access_token(refresh))
    url = "/api/repairs/issues/fix"
    answer = await client.post(
        url, json={"handler": DOMAIN, "issue_id": found.issue_id}
    )
    flow = await answer.json()
    assert flow["menu_options"] == ["send", "discard"]
    step = "discard" if choice == "discard" else "send"
    answer = await client.post(f"{url}/{flow['flow_id']}", json={"next_step_id": step})
    result = await answer.json()
    await hass.async_block_till_done()

    assert len(sent(aioclient_mock)) == (0 if choice == "discard" else 1)
    if choice in ("send", "discard"):
        assert result["type"] == "create_entry"
        assert issue(hass, entry) is None
        assert pending(hass, entry) == []
    elif choice == "refused":
        assert result["reason"] == "rejected"
        assert issue(hass, entry).translation_key == "charging_refused"
    else:
        assert result["reason"] == "postponed"
        assert issue(hass, entry) is None
        assert pending(hass, entry) == ["unsure"]


# --- Réglages ----------------------------------------------------------------


async def test_options(hass, aioclient_mock, entry) -> None:
    mock_custos(aioclient_mock)
    await setup(hass, entry)
    hass.states.async_set(METER, 1, KWH)
    hass.states.async_set("sensor.power", 1, {"unit_of_measurement": "W"})
    options = hass.config_entries.options

    async def open_settings():
        flow = await options.async_init(entry.entry_id)
        assert flow["menu_options"] == ["general", "charging"]
        # Un seul véhicule : pas de question inutile
        return await options.async_configure(
            flow["flow_id"], {"next_step_id": "charging"}
        )

    base = {"grouping": "month", "automatic": False, "tariff": "peak"}
    flow = await open_settings()
    assert flow["step_id"] == "charging_settings"
    own = state_of(hass, entry, "charge_year").entity_id
    for entity, error in (("sensor.power", "not_energy"), (own, "own_entity")):
        flow = await options.async_configure(
            flow["flow_id"], {**base, "energy_entity": entity}
        )
        assert flow["errors"] == {"energy_entity": error}
    flow = await options.async_configure(
        flow["flow_id"], {**base, "energy_entity": METER}
    )
    assert flow["step_id"] == "charging_peak"
    prices = {k: v for k, v in PEAK.items() if k != "tariff"}
    flow = await options.async_configure(
        flow["flow_id"], {**prices, "off_peak_periods": "la nuit"}
    )
    assert flow["errors"] == {"off_peak_periods": "invalid_periods"}
    flow = await options.async_configure(flow["flow_id"], prices)
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    saved = {CAR: {**base, "energy_entity": METER, **prices}}
    assert entry.options["charging"] == saved
    assert entry.options["vehicles"] == [CAR]
    assert state_of(hass, entry, "home_charging_energy") is not None

    # Le diagnostic ne contient pas l'identifiant du véhicule
    text = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert CAR not in text
    assert METER in text

    # L'écran général conserve ces réglages
    flow = await options.async_init(entry.entry_id)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "general"})
    await options.async_configure(
        flow["flow_id"], {"vehicles": [CAR], "scan_interval": 45}
    )
    await hass.async_block_till_done()
    assert entry.options["charging"] == saved

    # Champ vidé : suivi arrêté
    flow = await open_settings()
    flow = await options.async_configure(flow["flow_id"], base)
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert "charging" not in entry.options
    assert state_of(hass, entry, "home_charging_energy") is None


async def test_options_without_chargeable_vehicle(hass, aioclient_mock, entry) -> None:
    mock_custos(
        aioclient_mock, vehicles=[vehicle(motorisation="diesel", rechargeable=False)]
    )
    await setup(hass, entry)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["step_id"] == "general"


async def test_storage_is_written(
    hass, freezer, entry, start, at, hass_storage
) -> None:
    await start()
    await at("2026-12-20T14:00", 103)
    freezer.tick(timedelta(seconds=40))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    data = hass_storage[f"custos.charging.{entry.entry_id}"]["data"]
    assert data[CAR]["bucket"]["kwh"] == 3
