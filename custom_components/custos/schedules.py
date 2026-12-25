"""Calcul des échéances, identique à l'écran Échéances de Custos.

L'API renvoie les règles (intervalle, dernière réalisation), pas la date prévue.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

DEFAULT_ALERT_MONTHS = 2
DEFAULT_ALERT_KM = 2000

OVERDUE = "overdue"
SOON = "soon"
OK = "ok"
_RANK = {OVERDUE: 0, SOON: 1, OK: 2}

LABELS = {
    "fr": {
        "ct": "Contrôle technique",
        "controle_technique": "Contrôle technique",
        "revision": "Révision",
        "vidange": "Vidange",
        "pneus": "Pneus",
        "freins": "Freins",
        "courroie_distribution": "Courroie de distribution",
        "filtre_habitacle": "Filtre d'habitacle",
        "filtre_air": "Filtre à air",
        "custom": "Échéance",
    },
    "en": {
        "ct": "Roadworthiness test",
        "controle_technique": "Roadworthiness test",
        "revision": "Service",
        "vidange": "Oil change",
        "pneus": "Tyres",
        "freins": "Brakes",
        "courroie_distribution": "Timing belt",
        "filtre_habitacle": "Cabin filter",
        "filtre_air": "Air filter",
        "custom": "Reminder",
    },
}


@dataclass(frozen=True, slots=True)
class Schedule:
    """Prochaine occurrence d'une échéance."""

    id: str | None
    label: str
    status: str
    due_date: date | None
    due_km: int | None
    days_left: int | None
    km_left: int | None
    urgency: float

    def as_dict(self) -> dict[str, Any]:
        """Forme lisible dans les attributs d'une entité."""
        return {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "due_km": self.due_km,
            "days_left": self.days_left,
            "km_left": self.km_left,
        }


def add_months(day: date, months: int) -> date:
    """Ajoute des mois ; un jour inexistant déborde sur le mois suivant, comme Custos."""
    index = day.year * 12 + day.month - 1 + months
    first = date(index // 12, index % 12 + 1, 1)
    return first + timedelta(days=day.day - 1)


def _compute(
    raw: dict[str, Any], mileage: int | None, today: date, labels: dict[str, str]
) -> Schedule | None:
    last = raw.get("lastEvent") or {}
    ref_date = last.get("dateReelle") or raw.get("dateReference")
    ref_km = last.get("kmReel")
    if ref_km is None:
        ref_km = raw.get("kmReference")

    months, interval_km = raw.get("intervalleMonths"), raw.get("intervalleKm")
    due_date = due_km = days_left = km_left = None
    if raw.get("declencheurDate") and months is not None and ref_date:
        due_date = add_months(date.fromisoformat(ref_date[:10]), months)
        days_left = (due_date - today).days
    if raw.get("declencheurKm") and interval_km is not None and ref_km is not None:
        due_km = ref_km + interval_km
        if mileage is not None:
            km_left = due_km - mileage
    if due_date is None and due_km is None:
        return None

    alert_months, alert_km = raw.get("seuilAlerteMonths"), raw.get("seuilAlerteKm")
    alert_days = (DEFAULT_ALERT_MONTHS if alert_months is None else alert_months) * 30
    alert_km = DEFAULT_ALERT_KM if alert_km is None else alert_km

    def reached(limit_days: int, limit_km: int) -> bool:
        return (days_left is not None and days_left <= limit_days) or (
            km_left is not None and km_left <= limit_km
        )

    status = (
        OVERDUE if reached(-1, -1) else SOON if reached(alert_days, alert_km) else OK
    )
    # Jours et km ramenés à une même échelle (30 jours = 1 000 km) pour le tri
    urgency = min(
        days_left / 30 if days_left is not None else float("inf"),
        km_left / 1000 if km_left is not None else float("inf"),
    )
    return Schedule(
        raw.get("id"),
        _label(raw, labels),
        status,
        due_date,
        due_km,
        days_left,
        km_left,
        urgency,
    )


def _label(raw: dict[str, Any], labels: dict[str, str]) -> str:
    kind = raw.get("type", "custom")
    return (raw.get("libelle") or "").strip() or labels.get(kind, kind)


def schedule_names(raw: dict[str, Any]) -> list[str]:
    """Noms acceptés pour désigner une échéance, en français puis en anglais."""
    return [_label(raw, LABELS["fr"]), _label(raw, LABELS["en"])]


def compute_schedules(
    rows: list[dict[str, Any]], mileage: int | None, today: date, language: str
) -> list[Schedule]:
    """Échéances calculables, de la plus urgente à la plus lointaine."""
    labels = LABELS["fr" if language.startswith("fr") else "en"]
    found = (_compute(row, mileage, today, labels) for row in rows)
    return sorted(
        (s for s in found if s is not None), key=lambda s: (_RANK[s.status], s.urgency)
    )
