"""Calcul des recharges à domicile : compteur, tarif et regroupement.

Sans appel à Home Assistant ni à Custos ; voir tracker.py pour le suivi.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
import re
from typing import Any

from .const import LOGGER

MONTH = "month"
WEEK = "week"
CHARGE = "charge"
GROUPINGS = (MONTH, WEEK, CHARGE)

FIXED = "fixed"
PEAK = "peak"
ENTITY = "entity"
TARIFFS = (FIXED, PEAK, ENTITY)

# À valider, à envoyer, envoyée sans réponse, refusée, impossible à vérifier
WAITING = "waiting"
QUEUED = "queued"
UNSURE = "unsure"
REFUSED = "refused"
UNCONFIRMED = "unconfirmed"

# Au-delà, un écart de compteur est une erreur de mesure, pas une recharge
MAX_KW = 25
MIN_GAP = 300
# Une remise à zéro au-dessus de ce niveau ne vient pas d'un compteur de session
SESSION_KWH = 100
# Baisse tolérée sans y voir une remise à zéro
NOISE = 0.01
# En dessous (veille de la borne), l'énergie est reportée sur la dépense suivante
MIN_KWH = 0.5
# Une recharge est finie après ce délai sans consommation notable
IDLE_SECONDS = 2 * 3600
ACTIVE_KWH = 0.2


@dataclass(slots=True)
class Meter:
    """Dernier relevé du compteur choisi."""

    entity: str
    value: float | None = None
    at: float = 0
    # Relevé d'avant une remise à zéro, pour reconnaître un simple trou de mesure
    previous: float | None = None

    def read(self, value: float, now: float) -> float:
        """Énergie consommée depuis le relevé précédent, en kWh."""
        before, elapsed = self.value, max(now - self.at, MIN_GAP)
        if before is None:
            self.value, self.at = value, now
            return 0
        if before * (1 - NOISE) <= value <= before:
            return 0
        possible = MAX_KW * elapsed / 3600
        if value < before:
            self.previous = before
            used = value
        else:
            used = value - before
            if self.previous is not None and value >= self.previous:
                # Le compteur retrouve son niveau : la remise à zéro était fausse
                if used > possible or self.previous >= SESSION_KWH:
                    used = value - self.previous
                self.previous = None
        self.value, self.at = value, now
        if used > possible:
            LOGGER.warning(
                "Ignored an impossible change of %s: %s to %s kWh",
                self.entity,
                before,
                value,
            )
            return 0
        return used


@dataclass(slots=True)
class Bucket:
    """Énergie de la période en cours, pas encore transformée en dépense."""

    group: str
    key: str
    start: float
    last_day: str
    active_at: float
    kwh: float = 0
    cost: float = 0
    # Énergie en attente d'un prix
    unpriced: float = 0
    active_kwh: float = 0

    def add(self, kwh: float, price: float | None, now: datetime) -> None:
        """Ajoute l'énergie consommée, au prix du moment."""
        self.kwh += kwh
        self.unpriced += kwh
        self.settle(price)
        self.last_day = now.date().isoformat()
        if self.kwh - self.active_kwh >= ACTIVE_KWH:
            self.active_kwh, self.active_at = self.kwh, now.timestamp()

    def settle(self, price: float | None) -> None:
        """Chiffre l'énergie en attente de prix."""
        if price is not None:
            self.cost += self.unpriced * price
            self.unpriced = 0

    def ended(self, now: datetime) -> bool:
        """Vrai si la période ou la recharge est terminée."""
        if self.group == CHARGE:
            return (
                self.kwh >= MIN_KWH and now.timestamp() - self.active_at >= IDLE_SECONDS
            )
        return self.key != period_key(self.group, now.date())

    def expense_date(self) -> str:
        """Dernier jour de la période, ou jour de la recharge."""
        day = date.fromisoformat(self.last_day)
        if self.group == MONTH:
            day = day.replace(day=monthrange(day.year, day.month)[1])
        elif self.group == WEEK:
            day += timedelta(days=7 - day.isoweekday())
        return day.isoformat()


@dataclass(slots=True)
class Charge:
    """Dépense prête à être envoyée à Custos."""

    date: str
    kwh: float
    cost: float
    note: str
    status: str
    message: str = ""


@dataclass(slots=True)
class Ledger:
    """Tout ce qui est conservé pour un véhicule."""

    meter: Meter | None = None
    bucket: Bucket | None = None
    pending: list[Charge] = field(default_factory=list)
    last_price: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """Contenu à enregistrer."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Ledger:
        """Relit un contenu enregistré."""
        meter, bucket = data.get("meter"), data.get("bucket")
        return cls(
            meter=Meter(**meter) if meter else None,
            bucket=Bucket(**bucket) if bucket else None,
            pending=[Charge(**row) for row in data.get("pending", [])],
            last_price=data.get("last_price"),
        )


def period_key(group: str, day: date) -> str:
    """Identifie le mois ou la semaine d'une date."""
    if group == MONTH:
        return f"{day.year}-{day.month:02}"
    if group == WEEK:
        year, week, _ = day.isocalendar()
        return f"{year}-W{week:02}"
    return ""


def parse_periods(text: str) -> list[tuple[int, int]]:
    """Plages « 22:30-06:30, 12h-14h » en minutes. ValueError si invalide."""
    periods = []
    for part in filter(None, (p.strip() for p in re.split(r"[,;\n]", text))):
        bounds = re.split(r"\s*[-–]\s*", part)
        if len(bounds) != 2:
            raise ValueError(part)
        start, end = (_minutes(bound) for bound in bounds)
        if start == end:
            raise ValueError(part)
        periods.append((start, end))
    if not periods:
        raise ValueError("No period")
    return periods


def _minutes(text: str) -> int:
    match = re.fullmatch(r"(\d{1,2})(?:[:hH](\d{2})?)?", text.strip())
    if not match:
        raise ValueError(text)
    minutes = int(match[1]) * 60 + int(match[2] or 0)
    if int(match[2] or 0) > 59 or minutes > 24 * 60:
        raise ValueError(text)
    return minutes % (24 * 60)


def in_periods(periods: list[tuple[int, int]], now: datetime) -> bool:
    """Vrai si l'heure est dans une plage, y compris à cheval sur minuit."""
    minute = now.hour * 60 + now.minute
    return any(
        start <= minute < end if start < end else minute >= start or minute < end
        for start, end in periods
    )
