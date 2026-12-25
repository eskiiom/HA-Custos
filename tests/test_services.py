"""Actions : ce qui est envoyé à Custos, et ce qui est refusé."""

import re

import aiohttp
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
import pytest
import voluptuous as vol
import yaml

from custom_components.custos.const import DOMAIN
from custom_components.custos.services import (
    ADD_EXPENSE_SCHEMA,
    CATEGORIES,
    MARK_SCHEDULE_DONE_SCHEMA,
    UPDATE_MILEAGE_SCHEMA,
)

from .conftest import (
    CAR,
    LOCAL,
    OWNER_RIGHTS,
    PUBLIC,
    TOKEN,
    mock_custos,
    schedule,
    vehicle,
)
from .test_init import FOLDER, setup

API = f"{LOCAL}/api/v1"
EXPENSES = f"{API}/expenses"


@pytest.fixture(autouse=True)
def _today(freezer) -> None:
    freezer.move_to("2026-12-23 12:00:00+00:00")


@pytest.fixture
async def call(hass, aioclient_mock, entry):
    """Appelle une action sur le véhicule de test."""
    mock_custos(aioclient_mock)
    await setup(hass, entry)
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]

    async def _call(action: str, **data):
        data.setdefault("device_id", device.id)
        return await hass.services.async_call(
            DOMAIN,
            action,
            data,
            blocking=True,
            return_response=action == "add_expense",
        )

    return _call


def sent(mock, method: str = "POST") -> list:
    """Corps des écritures envoyées."""
    return [c[2] for c in mock.mock_calls if c[0].upper() == method]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            {"category": "lavage", "amount": 12},
            {"category": "lavage", "date": "2026-12-23", "montant": "12.00"},
        ),
        # Prix au litre calculé
        (
            {"category": "carburant", "amount": "62.40", "volume": 40, "mileage": 5e4},
            {
                "category": "carburant",
                "date": "2026-12-23",
                "montant": "62.40",
                "volumeL": "40.000",
                "prixParL": "1.5600",
                "pleinComplet": True,
                "km": 50000,
            },
        ),
        # Montant calculé, recharge à domicile par défaut
        (
            {
                "category": "recharge",
                "energy": 10.5,
                "price_per_kwh": 0.2,
                "date": "2026-12-01",
                "note": "Garage",
                "work": True,
            },
            {
                "category": "recharge",
                "date": "2026-12-01",
                "montant": "2.10",
                "energieKwh": "10.500",
                "prixParKwh": "0.2000",
                "typeBorne": "domicile",
                "note": "Garage",
                "travail": True,
            },
        ),
        # Les trois valeurs données sont gardées telles quelles
        (
            {
                "category": "carburant",
                "amount": 50,
                "volume": 30,
                "price_per_liter": 1.7,
                "full_tank": False,
                "place": "Station",
            },
            {
                "category": "carburant",
                "date": "2026-12-23",
                "montant": "50.00",
                "volumeL": "30.000",
                "prixParL": "1.7000",
                "pleinComplet": False,
                "prestataireOrLieu": "Station",
            },
        ),
    ],
)
async def test_add_expense(call, aioclient_mock, data, expected) -> None:
    aioclient_mock.post(EXPENSES, status=201, json={"id": "e1"})
    answer = await call("add_expense", **data)
    assert answer == {"expense_id": "e1", "amount": float(expected["montant"])}
    assert sent(aioclient_mock) == [{"vehicleId": CAR, **expected}]
    write = next(c for c in aioclient_mock.mock_calls if c[0].upper() == "POST")
    assert write[3]["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"category": "lavage"}, "amount_missing"),
        ({"category": "carburant", "volume": 40}, "amount_missing"),
        ({"category": "carburant", "price_per_liter": 2}, "quantity_missing"),
        ({"category": "lavage", "amount": 5, "volume": 3}, "wrong_category"),
        ({"category": "carburant", "amount": 5, "energy": 3}, "wrong_category"),
        ({"category": "lavage", "amount": 5, "device_id": "x"}, "not_a_vehicle"),
    ],
)
async def test_add_expense_refused(call, aioclient_mock, data, key) -> None:
    with pytest.raises(ServiceValidationError) as error:
        await call("add_expense", **data)
    assert error.value.translation_key == key
    assert not sent(aioclient_mock)


@pytest.mark.parametrize(
    "data",
    [
        {"amount": -1},
        {"amount": "nan"},
        {"amount": "inf"},
        {"amount": 5, "mileage": "inf"},
        {"volume": 0},
        {"amount": 5, "category": "assurance"},
        {"amount": 5, "note": "x" * 2001},
    ],
)
def test_add_expense_schema(data) -> None:
    with pytest.raises(vol.Invalid):
        ADD_EXPENSE_SCHEMA({"device_id": "d", "category": "carburant", **data})


@pytest.mark.parametrize(
    ("answer", "key", "reached_public"),
    [
        # Réponse perdue : surtout ne pas renvoyer ailleurs
        ({"exc": TimeoutError()}, "uncertain", False),
        ({"exc": aiohttp.ServerDisconnectedError()}, "uncertain", False),
        ({"status": 504}, "uncertain", False),
        ({"status": 500}, "uncertain", False),
        ({"exc": aiohttp.ConnectionTimeoutError()}, None, True),
        ({"status": 400, "json": {"error": "Motif"}}, "rejected", False),
        ({"status": 403, "json": {"error": "Motif"}}, "rejected", False),
        ({"status": 429, "headers": {"Retry-After": "7"}}, "rate_limited", False),
        ({"status": 401}, "invalid_auth", False),
        ({"status": 301}, "unexpected", False),
    ],
)
async def test_no_duplicate(
    hass, call, aioclient_mock, answer, key, reached_public
) -> None:
    aioclient_mock.post(EXPENSES, **answer)
    aioclient_mock.post(f"{PUBLIC}/api/v1/expenses", status=201, json={"id": "e2"})
    if key is None:
        assert (await call("add_expense", category="lavage", amount=5))[
            "expense_id"
        ] == "e2"
    else:
        with pytest.raises(HomeAssistantError) as error:
            await call("add_expense", category="lavage", amount=5)
        assert error.value.translation_key == key
        if key == "rejected":
            assert error.value.translation_placeholders == {"message": "Motif"}
    assert len(sent(aioclient_mock)) == (2 if reached_public else 1)
    reauth = [f["context"]["source"] for f in hass.config_entries.flow.async_progress()]
    assert reauth == (["reauth"] if key == "invalid_auth" else [])


async def test_unreachable(call, aioclient_mock) -> None:
    for base in (LOCAL, PUBLIC):
        aioclient_mock.post(
            f"{base}/api/v1/expenses", exc=aiohttp.ConnectionTimeoutError()
        )
    with pytest.raises(HomeAssistantError) as error:
        await call("add_expense", category="lavage", amount=5)
    assert error.value.translation_key == "cannot_connect"


async def test_update_mileage(call, aioclient_mock) -> None:
    aioclient_mock.patch(f"{API}/vehicles/{CAR}/km", json={"id": CAR})
    with pytest.raises(ServiceValidationError) as error:
        await call("update_mileage", mileage=49999)
    assert error.value.translation_key == "mileage_lower"
    # Même valeur : rien à envoyer, pour ne pas remplir le journal de Custos
    await call("update_mileage", mileage=50000)
    assert not sent(aioclient_mock, "PATCH")

    await call("update_mileage", mileage="50123.7")
    await call("update_mileage", mileage=49999, allow_lower=True)
    assert sent(aioclient_mock, "PATCH") == [{"km": 50123}, {"km": 49999}]


async def test_mark_schedule_done(call, aioclient_mock) -> None:
    done = f"{API}/vehicles/{CAR}/schedules"
    aioclient_mock.post(f"{done}/s1/done", status=201, json={})
    aioclient_mock.post(f"{done}/s2/done", status=201, json={})
    # Nom français, nom anglais, libellé libre et identifiant
    for name in ("vidange", "Oil change", " LAVAGE ", "s1"):
        await call("mark_schedule_done", schedule=name)
    await call("mark_schedule_done", schedule="s1", date="2026-12-01", mileage=51000)
    paths = [
        c[1].path.split("/")[-2]
        for c in aioclient_mock.mock_calls
        if c[0].upper() == "POST"
    ]
    assert paths == ["s1", "s1", "s2", "s1", "s1"]
    assert sent(aioclient_mock)[0] == {"dateReelle": "2026-12-23"}
    assert sent(aioclient_mock)[-1] == {"dateReelle": "2026-12-01", "kmReel": 51000}

    with pytest.raises(ServiceValidationError) as error:
        await call("mark_schedule_done", schedule="Pneus")
    assert error.value.translation_placeholders == {"names": "Vidange, Lavage"}


async def test_ambiguous_schedule(hass, call, aioclient_mock) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{API}/vehicles/{CAR}/schedules", json=[schedule(), schedule(id="s9")]
    )
    with pytest.raises(ServiceValidationError) as error:
        await call("mark_schedule_done", schedule="Vidange")
    assert error.value.translation_placeholders == {"ids": "s1, s9"}


async def test_read_only_share(hass, aioclient_mock, entry) -> None:
    rights = {**OWNER_RIGHTS, "canWrite": False}
    mock_custos(aioclient_mock, vehicles=[vehicle(isOwner=False, permissions=rights)])
    await setup(hass, entry)
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    data = {"device_id": device.id, "mileage": 60000}
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(DOMAIN, "update_mileage", data, blocking=True)
    assert error.value.translation_key == "no_write_access"

    # Compte déconnecté : l'action existe toujours et l'explique
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(DOMAIN, "update_mileage", data, blocking=True)
    assert error.value.translation_key == "not_loaded"


def test_descriptions_match() -> None:
    """Formulaires, schémas et traductions décrivent les mêmes champs."""
    forms = yaml.safe_load((FOLDER / "services.yaml").read_text("utf-8"))
    texts = yaml.safe_load((FOLDER / "translations" / "fr.json").read_text("utf-8"))
    schemas = {
        "add_expense": ADD_EXPENSE_SCHEMA,
        "update_mileage": UPDATE_MILEAGE_SCHEMA,
        "mark_schedule_done": MARK_SCHEDULE_DONE_SCHEMA,
    }
    assert set(forms) == set(schemas) == set(texts["services"])
    for name, form in forms.items():
        fields = {}
        for key, field in form["fields"].items():
            fields |= field.get("fields", {key: field})
        assert set(fields) == {str(k) for k in schemas[name].schema}
        assert set(fields) == set(texts["services"][name]["fields"])
    options = forms["add_expense"]["fields"]["category"]["selector"]["select"]
    assert tuple(options["options"]) == CATEGORIES
    assert set(texts["selector"]["category"]["options"]) == set(CATEGORIES)
    code = (FOLDER / "services.py").read_text("utf-8")
    used = set(re.findall(r'_(?:invalid|failed)\(\s*"(\w+)"', code))
    # Utilisé par le bouton des recharges
    assert used | {"charging_postponed"} == set(texts["exceptions"])
