"""Données fictives, au format de l'API Custos v2.39."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.custos.const import DOMAIN

LOCAL = "http://custos.local:8080"
PUBLIC = "https://custos.example.org"
TOKEN = "cst_test"
OWNER = "00000000-0000-4000-8000-00000000000a"
CAR = "00000000-0000-4000-8000-000000000001"
SHARED = "00000000-0000-4000-8000-000000000002"

OWNER_RIGHTS = {
    "seeIdentity": True,
    "seeExpensesList": True,
    "seeAmounts": True,
    "seeFinance": True,
    "seeInsuranceAmount": True,
    "statsLevel": "full",
    "canWrite": True,
}
ANONYMOUS_RIGHTS = {
    "seeIdentity": False,
    "seeExpensesList": False,
    "seeAmounts": False,
    "seeFinance": False,
    "seeInsuranceAmount": False,
    "statsLevel": "aggregate",
    "canWrite": False,
}


def vehicle(**changes: Any) -> dict[str, Any]:
    """Hybride rechargeable dont on est propriétaire."""
    return {
        "id": CAR,
        "ownerId": OWNER,
        "marque": "Exemple",
        "modele": "Berline",
        "version": "Confort",
        "immat": "AA000AA",
        "vin": None,
        "motorisation": "hybride_es",
        "rechargeable": True,
        "kmAchat": 10000,
        "kmActuel": 50000,
        "prixAchat": "20000.00",
        "devise": "EUR",
        "isOwner": True,
        "permissions": OWNER_RIGHTS,
        **changes,
    }


def shared_vehicle() -> dict[str, Any]:
    """Électrique partagée en mode anonyme."""
    return vehicle(
        id=SHARED,
        ownerId="00000000-0000-4000-8000-00000000000b",
        modele="Citadine",
        immat=None,
        motorisation="electrique",
        prixAchat=None,
        isOwner=False,
        permissions=ANONYMOUS_RIGHTS,
    )


def stats(total: float) -> dict[str, Any]:
    """Réponse complète de /stats."""
    return {
        "periode": "an",
        "precedent": None,
        "byComposante": {
            "energie": 900.5,
            "entretien": 300,
            "assurance": 600,
            "credit": 0,
            "abonnement": 24,
        },
        "coutParKm": 0.182,
        "kmParcourus": 10000,
        "totalPeriode": total,
        "rembourse": 0,
        "conso": {
            "carburantL": 400,
            "rechargeKwh": 850.2,
            "prixMoyenCarburantL": 1.789,
            "prixMoyenKwh": 0.1812,
            "electrique": {"km": 4000, "kwh": 850.2, "kwh100": 21.3, "costKm": 0.04},
        },
    }


def schedule(**changes: Any) -> dict[str, Any]:
    """Vidange tous les 12 mois ou 15 000 km."""
    return {
        "id": "s1",
        "type": "vidange",
        "libelle": None,
        "declencheurDate": True,
        "declencheurKm": True,
        "dateReference": "2026-06-15",
        "kmReference": 45000,
        "intervalleMonths": 12,
        "intervalleKm": 15000,
        "seuilAlerteMonths": None,
        "seuilAlerteKm": None,
        "lastEvent": None,
        **changes,
    }


def mock_custos(
    mock: AiohttpClientMocker,
    base: str = LOCAL,
    vehicles: list[dict[str, Any]] | None = None,
) -> None:
    """Simule un Custos complet à une adresse."""
    api = f"{base}/api/v1"
    vehicles = [vehicle()] if vehicles is None else vehicles
    mock.get(f"{api}/vehicles", json=vehicles)
    for item in vehicles:
        url = f"{api}/vehicles/{item['id']}"
        if item["permissions"]["statsLevel"] == "aggregate":
            partial = {
                "periode": "an",
                "kmParcourus": 5000,
                "conso": {
                    "carburantL": None,
                    "rechargeKwh": 700,
                    "prixMoyenCarburantL": None,
                    "prixMoyenKwh": None,
                    "electrique": None,
                },
            }
            mock.get(f"{url}/stats", json=partial)
            mock.get(f"{url}/schedules", json=[])
            continue
        mock.get(f"{url}/stats?period=an", json=stats(1824.5))
        mock.get(f"{url}/stats?period=m1", json=stats(152.04))
        mock.get(
            f"{url}/schedules",
            json=[
                schedule(),
                schedule(
                    id="s2", type="custom", libelle="Lavage", dateReference="2025-01-10"
                ),
            ],
        )
    mock.get(
        f"{api}/expenses",
        json={
            "expenses": [],
            "total": {"count": 2, "montant": "87.40", "masked": False},
        },
    )


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Charge custom_components/custos."""


@pytest.fixture
def entry() -> MockConfigEntry:
    """Compte configuré avec les deux adresses."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        data={
            "url": LOCAL,
            "fallback_url": PUBLIC,
            "verify_ssl": True,
            "token": TOKEN,
        },
        options={"vehicles": [CAR], "scan_interval": 30},
    )
