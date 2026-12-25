"""Échéances : même résultat que l'écran Échéances de Custos."""

from datetime import date

import pytest

from custom_components.custos.schedules import add_months, compute_schedules

from .conftest import schedule

TODAY = date(2026, 12, 23)


def one(mileage: int | None = 50000, **changes):
    """Calcule une seule échéance."""
    return compute_schedules([schedule(**changes)], mileage, TODAY, "fr")[0]


@pytest.mark.parametrize(
    ("day", "months", "expected"),
    [
        (date(2026, 12, 15), 1, date(2027, 1, 15)),
        (date(2024, 2, 29), 24, date(2026, 3, 1)),
        # JavaScript : le 31 janvier + 1 mois donne le 3 mars
        (date(2026, 1, 31), 1, date(2026, 3, 3)),
    ],
)
def test_add_months(day: date, months: int, expected: date) -> None:
    assert add_months(day, months) == expected


def test_date_and_km() -> None:
    result = one()
    assert result.as_dict() == {
        "id": "s1",
        "label": "Vidange",
        "status": "ok",
        "due_date": "2027-06-15",
        "due_km": 60000,
        "days_left": 174,
        "km_left": 10000,
    }


def test_last_event_replaces_reference() -> None:
    result = one(lastEvent={"dateReelle": "2026-10-01", "kmReel": 48000})
    assert (result.due_date, result.due_km) == (date(2027, 10, 1), 63000)


@pytest.mark.parametrize(
    ("mileage", "status"),
    [(57999, "ok"), (58000, "soon"), (60000, "soon"), (60001, "overdue")],
)
def test_km_limits(mileage: int, status: str) -> None:
    assert one(mileage).status == status


@pytest.mark.parametrize(
    ("reference", "status"),
    [
        ("2026-02-22", "ok"),
        ("2026-02-21", "soon"),
        ("2025-12-23", "soon"),
        ("2025-12-22", "overdue"),
    ],
)
def test_date_limits(reference: str, status: str) -> None:
    assert one(dateReference=reference).status == status


def test_own_threshold() -> None:
    assert one(seuilAlerteKm=10000).status == "soon"
    # Un seuil à 0 n'est pas remplacé par la valeur par défaut
    assert one(59999, seuilAlerteKm=0).status == "ok"


def test_unknown_mileage_and_uncomputable() -> None:
    assert one(None).km_left is None
    rows = [schedule(declencheurDate=False, declencheurKm=False)]
    assert compute_schedules(rows, 1, TODAY, "fr") == []


def test_order_and_language() -> None:
    rows = [
        schedule(),
        schedule(type="freins", kmReference=36000),
        schedule(type="ct", libelle="Mon CT", dateReference="2025-01-01"),
    ]
    labels = [s.label for s in compute_schedules(rows, 50000, TODAY, "en-GB")]
    assert labels == ["Mon CT", "Brakes", "Oil change"]
