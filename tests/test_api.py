"""Client : adresses, secours, erreurs."""

import ssl
from unittest.mock import Mock

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.custos.api import (
    CustosAuthError,
    CustosClient,
    CustosConnectionError,
    CustosError,
    CustosRateLimitError,
    normalize_url,
)

from .conftest import LOCAL, PUBLIC, TOKEN

VEHICLES = "/api/v1/vehicles"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://custos.example.org/", "https://custos.example.org"),
        (" https://custos.example.org/api/v1/ ", "https://custos.example.org"),
        ("https://custos.example.org/api", "https://custos.example.org"),
        ("http://192.0.2.1:8080", "http://192.0.2.1:8080"),
        ("https://example.org/custos/?a=1#b", "https://example.org/custos"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw", ["custos.example.org", "ftp://a.b", "https://u:p@a.b", "", "http://"]
)
def test_normalize_url_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_url(raw)


@pytest.fixture
def client(hass, aioclient_mock) -> CustosClient:
    return CustosClient(async_get_clientsession(hass), [LOCAL, PUBLIC], TOKEN)


@pytest.mark.parametrize(
    "failure",
    [
        {"exc": aiohttp.ClientError()},
        {"exc": TimeoutError()},
        {"status": 502},
        # Certificat refusé : aussi une ValueError, à ne pas confondre
        {
            "exc": aiohttp.ClientConnectorCertificateError(
                Mock(), ssl.SSLCertVerificationError()
            )
        },
    ],
)
async def test_fallback_then_back_to_primary(client, aioclient_mock, failure) -> None:
    aioclient_mock.get(LOCAL + VEHICLES, **failure)
    aioclient_mock.get(PUBLIC + VEHICLES, json=[])
    assert await client.vehicles() == []
    assert client.active_url == PUBLIC
    # L'adresse qui répond est gardée pour les requêtes suivantes
    await client.vehicles()
    assert aioclient_mock.call_count == 3

    aioclient_mock.clear_requests()
    aioclient_mock.get(LOCAL + VEHICLES, json=[])
    client.prefer_primary()
    await client.vehicles()
    assert client.active_url == LOCAL


async def test_all_addresses_down(client, aioclient_mock) -> None:
    aioclient_mock.get(LOCAL + VEHICLES, exc=TimeoutError())
    aioclient_mock.get(PUBLIC + VEHICLES, exc=TimeoutError())
    with pytest.raises(CustosConnectionError):
        await client.vehicles()


async def test_auth_error_does_not_use_fallback(client, aioclient_mock) -> None:
    aioclient_mock.get(LOCAL + VEHICLES, status=401)
    with pytest.raises(CustosAuthError):
        await client.vehicles()
    assert aioclient_mock.call_count == 1


async def test_rate_limit(client, aioclient_mock) -> None:
    aioclient_mock.get(LOCAL + VEHICLES, status=429, headers={"Retry-After": "42"})
    with pytest.raises(CustosRateLimitError) as err:
        await client.vehicles()
    assert err.value.retry_after == 42


@pytest.mark.parametrize(
    "answer", [{"status": 301}, {"text": "<html>"}, {"json": {"error": "x"}}]
)
async def test_not_custos(client, aioclient_mock, answer) -> None:
    aioclient_mock.get(LOCAL + VEHICLES, **answer)
    with pytest.raises(CustosError):
        await client.vehicles()


async def test_masked_total(client, aioclient_mock) -> None:
    aioclient_mock.get(
        f"{LOCAL}/api/v1/expenses", json={"total": {"montant": "0.00", "masked": True}}
    )
    assert await client.expenses_total("x", "2026-12-01", "2026-12-31") is None
