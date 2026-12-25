"""Client de l'API REST de Custos (/api/v1), avec adresse de secours facultative."""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

import aiohttp
from yarl import URL

TIMEOUT = aiohttp.ClientTimeout(total=15, connect=5)
DEFAULT_RETRY_AFTER = 60
# Réponses du proxy quand Custos est arrêté : traitées comme une coupure
UNAVAILABLE = {
    HTTPStatus.BAD_GATEWAY,
    HTTPStatus.SERVICE_UNAVAILABLE,
    HTTPStatus.GATEWAY_TIMEOUT,
}


class CustosError(Exception):
    """Erreur de l'API Custos."""


class CustosConnectionError(CustosError):
    """Custos est injoignable."""


class CustosUnreachableError(CustosConnectionError):
    """Connexion impossible : la requête n'est pas partie."""


class CustosServerError(CustosError):
    """Erreur interne de Custos."""


class CustosUncertainError(CustosError):
    """Saisie envoyée, sans savoir si Custos l'a enregistrée."""


class CustosRejectedError(CustosError):
    """Saisie refusée ; le message vient de Custos."""


class CustosAuthError(CustosError):
    """Jeton inconnu ou révoqué."""


class CustosForbiddenError(CustosError):
    """Accès refusé (compte bloqué, compte démo ou droits insuffisants)."""


class CustosNotFoundError(CustosError):
    """Élément introuvable."""


class CustosRateLimitError(CustosError):
    """Trop de requêtes."""

    def __init__(self, retry_after: int) -> None:
        """Mémorise le délai demandé, en secondes."""
        super().__init__(f"Too many requests, retry in {retry_after} s")
        self.retry_after = retry_after


def normalize_url(raw: str) -> str:
    """Adresse de base de Custos, sans /api ni /api/v1. ValueError si invalide."""
    url = URL(raw.strip())
    if url.scheme not in ("http", "https") or not url.host or url.user or url.password:
        raise ValueError("Invalid address")
    path = url.path.rstrip("/")
    for suffix in ("/api/v1", "/api"):
        if path.endswith(suffix):
            path = path.removesuffix(suffix)
            break
    return str(url.with_path(path or "/")).rstrip("/")


class CustosClient:
    """Client de l'API. Essaie les adresses dans l'ordre et garde celle qui répond."""

    def __init__(
        self, session: aiohttp.ClientSession, urls: list[str], token: str
    ) -> None:
        """Prépare le client."""
        self._session = session
        self._urls = urls
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        self._active = 0

    @property
    def active_url(self) -> str:
        """Adresse utilisée par la dernière requête réussie."""
        return self._urls[self._active]

    def prefer_primary(self) -> None:
        """Repart de l'adresse principale à la prochaine requête."""
        self._active = 0

    async def get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        """GET sur /api/v1. Passe à l'adresse suivante seulement en cas de coupure."""
        return await self._try_urls(CustosConnectionError, "GET", path, params=params)

    async def send(self, method: str, path: str, body: Mapping[str, Any]) -> Any:
        """Écriture sur /api/v1.

        L'adresse suivante n'est essayée que si la requête n'est pas partie : une
        réponse perdue peut cacher une saisie enregistrée, à ne pas envoyer deux fois.
        """
        try:
            return await self._try_urls(CustosUnreachableError, method, path, json=body)
        except CustosUnreachableError:
            raise
        except (CustosConnectionError, CustosServerError) as err:
            raise CustosUncertainError(str(err)) from err

    async def _try_urls(
        self, retry_on: type[CustosError], method: str, path: str, **kwargs: Any
    ) -> Any:
        order = [
            self._active,
            *(i for i in range(len(self._urls)) if i != self._active),
        ]
        error: CustosError = CustosConnectionError("No address")
        for index in order:
            try:
                result = await self._request(method, self._urls[index], path, **kwargs)
            except retry_on as err:
                error = err
                continue
            self._active = index
            return result
        raise error

    async def _request(self, method: str, base: str, path: str, **kwargs: Any) -> Any:
        try:
            async with self._session.request(
                method,
                f"{base}/api/v1{path}",
                **kwargs,
                headers=self._headers,
                timeout=TIMEOUT,
                # Le jeton ne doit pas suivre une redirection vers un autre hôte
                allow_redirects=False,
            ) as response:
                status = response.status
                if status == HTTPStatus.UNAUTHORIZED:
                    raise CustosAuthError("Unknown or revoked token")
                if status == HTTPStatus.FORBIDDEN:
                    raise CustosForbiddenError(await _message(response))
                if status == HTTPStatus.NOT_FOUND:
                    raise CustosNotFoundError(await _message(response))
                if status == HTTPStatus.TOO_MANY_REQUESTS:
                    raise CustosRateLimitError(_retry_after(response.headers))
                if status in UNAVAILABLE:
                    raise CustosConnectionError(f"HTTP {status}")
                if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
                    raise CustosServerError(f"HTTP {status}")
                if status in (HTTPStatus.BAD_REQUEST, HTTPStatus.CONFLICT):
                    raise CustosRejectedError(await _message(response))
                if status not in (HTTPStatus.OK, HTTPStatus.CREATED):
                    raise CustosError(f"Unexpected HTTP status {status}")
                return await response.json()
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as err:
            # En premier : une erreur de certificat est aussi une ValueError
            raise CustosUnreachableError(type(err).__name__) from err
        except (aiohttp.ContentTypeError, ValueError) as err:
            raise CustosError("The address does not answer like Custos") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CustosConnectionError(type(err).__name__) from err

    async def vehicles(self) -> list[dict[str, Any]]:
        """Véhicules actifs visibles par le compte."""
        result = await self.get("/vehicles")
        if not isinstance(result, list):
            raise CustosError("The address does not answer like Custos")
        return result

    async def stats(self, vehicle_id: str, period: str) -> dict[str, Any]:
        """Statistiques sur une période glissante (an, m1…)."""
        return await self.get(f"/vehicles/{vehicle_id}/stats", {"period": period})

    async def schedules(self, vehicle_id: str) -> list[dict[str, Any]]:
        """Échéances d'un véhicule."""
        return await self.get(f"/vehicles/{vehicle_id}/schedules")

    async def expenses_total(
        self, vehicle_id: str, start: str, end: str
    ) -> float | None:
        """Total des dépenses entre deux dates incluses (None si masqué)."""
        result = await self.get(
            "/expenses",
            {"vehicleIds": vehicle_id, "from": start, "to": end, "limit": "1"},
        )
        total = result["total"]
        return None if total.get("masked") else float(total["montant"])

    async def charges(self, vehicle_id: str, day: str) -> list[dict[str, Any]]:
        """Recharges enregistrées à une date."""
        result = await self.get(
            "/expenses",
            {
                "vehicleIds": vehicle_id,
                "categories": "recharge",
                "from": day,
                "to": day,
                "limit": "200",
            },
        )
        return result["expenses"]

    async def add_expense(self, expense: Mapping[str, Any]) -> dict[str, Any]:
        """Ajoute une dépense."""
        return await self.send("POST", "/expenses", expense)

    async def update_mileage(self, vehicle_id: str, mileage: int) -> None:
        """Remplace le kilométrage actuel."""
        await self.send("PATCH", f"/vehicles/{vehicle_id}/km", {"km": mileage})

    async def mark_schedule_done(
        self, vehicle_id: str, schedule_id: str, event: Mapping[str, Any]
    ) -> None:
        """Enregistre la réalisation d'une échéance."""
        path = f"/vehicles/{vehicle_id}/schedules/{schedule_id}/done"
        await self.send("POST", path, event)


async def _message(response: aiohttp.ClientResponse) -> str:
    """Motif du refus, donné par Custos."""
    try:
        return str((await response.json())["error"])[:300]
    except aiohttp.ContentTypeError, ValueError, KeyError, TypeError:
        return f"HTTP {response.status}"


def _retry_after(headers: Mapping[str, str]) -> int:
    try:
        return max(1, int(headers.get("Retry-After", DEFAULT_RETRY_AFTER)))
    except ValueError:
        return DEFAULT_RETRY_AFTER


def account_id(vehicles: list[dict[str, Any]]) -> str | None:
    """Identifiant du compte, lu sur un véhicule dont il est propriétaire."""
    return next((v["ownerId"] for v in vehicles if v.get("isOwner")), None)
