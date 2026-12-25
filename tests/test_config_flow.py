"""Écrans de configuration."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
import pytest

from custom_components.custos.const import DOMAIN

from .conftest import (
    CAR,
    LOCAL,
    OWNER,
    PUBLIC,
    SHARED,
    TOKEN,
    mock_custos,
    shared_vehicle,
    vehicle,
)

INPUT = {"url": f"{LOCAL}/api/v1", "verify_ssl": True, "token": f" {TOKEN} "}


async def start(hass, user_input):
    """Remplit le premier écran."""
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)


async def test_full_flow(hass, aioclient_mock) -> None:
    mock_custos(aioclient_mock, vehicles=[vehicle(), shared_vehicle()])
    mock_custos(aioclient_mock, PUBLIC, [vehicle(), shared_vehicle()])
    result = await start(hass, {**INPUT, "fallback_url": PUBLIC})
    assert result["step_id"] == "vehicles"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"vehicles": []}
    )
    assert result["errors"] == {"vehicles": "select_vehicle"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"vehicles": [CAR]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "url": LOCAL,
        "fallback_url": PUBLIC,
        "verify_ssl": True,
        "token": TOKEN,
    }
    assert result["options"] == {"vehicles": [CAR], "scan_interval": 30}
    assert result["result"].unique_id == OWNER
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("answer", "errors"),
    [
        ({"exc": TimeoutError()}, {"url": "cannot_connect"}),
        ({"status": 401}, {"base": "invalid_auth"}),
        ({"status": 403}, {"base": "forbidden"}),
        ({"status": 429}, {"base": "rate_limited"}),
        ({"status": 302}, {"url": "not_custos"}),
        ({"json": []}, {"base": "no_vehicles"}),
    ],
)
async def test_errors_then_success(hass, aioclient_mock, answer, errors) -> None:
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles", **answer)
    result = await start(hass, INPUT)
    assert result["errors"] == errors

    aioclient_mock.clear_requests()
    mock_custos(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["step_id"] == "vehicles"


async def test_bad_fallback_is_reported(hass, aioclient_mock) -> None:
    mock_custos(aioclient_mock)
    aioclient_mock.get(f"{PUBLIC}/api/v1/vehicles", exc=TimeoutError())
    result = await start(hass, {**INPUT, "fallback_url": PUBLIC})
    assert result["errors"] == {"fallback_url": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**INPUT, "url": "custos.local"}
    )
    assert result["errors"] == {"url": "invalid_url"}


async def test_same_account_twice(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    mock_custos(aioclient_mock)
    result = await start(hass, INPUT)
    assert result["reason"] == "already_configured"


async def test_second_account(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    mock_custos(aioclient_mock, vehicles=[shared_vehicle()])
    result = await start(hass, {**INPUT, "token": "cst_other"})
    assert result["step_id"] == "vehicles"


async def test_reauth(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    # L'adresse locale est en panne : le jeton est vérifié sur l'autre
    aioclient_mock.get(f"{LOCAL}/api/v1/vehicles", exc=TimeoutError())
    mock_custos(aioclient_mock, PUBLIC)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token": "cst_new"}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data == {
        "url": LOCAL,
        "fallback_url": PUBLIC,
        "verify_ssl": True,
        "token": "cst_new",
        "webhook_id": entry.data["webhook_id"],
    }
    await hass.async_block_till_done()


async def test_reauth_wrong_account(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    mock_custos(aioclient_mock, vehicles=[vehicle(ownerId="someone-else")])
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token": "cst_new"}
    )
    assert result["reason"] == "wrong_account"
    assert entry.data["token"] == TOKEN


async def test_reconfigure_removes_fallback(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "webhook_id": "abc"}
    )
    mock_custos(aioclient_mock, PUBLIC)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": PUBLIC, "verify_ssl": True}
    )
    assert result["reason"] == "reconfigure_successful"
    # L'adresse de réception déjà donnée à Custos ne change pas
    assert entry.data == {
        "url": PUBLIC,
        "verify_ssl": True,
        "token": TOKEN,
        "webhook_id": "abc",
    }
    await hass.async_block_till_done()


async def test_options_change_vehicles(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    mock_custos(aioclient_mock, vehicles=[vehicle(), shared_vehicle()])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "general"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"vehicles": [SHARED], "scan_interval": 60}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {"vehicles": [SHARED], "scan_interval": 60}
    assert entry.runtime_data.update_interval.total_seconds() == 3600
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [d.name for d in devices] == ["Exemple Citadine"]


async def test_options_when_offline(hass, aioclient_mock, entry) -> None:
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["reason"] == "not_loaded"
