"""Configuration de Custos dans l'interface de Home Assistant."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_URL,
    CONF_VERIFY_SSL,
    CONF_WEBHOOK_ID,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from . import create_client
from .api import (
    CustosAuthError,
    CustosConnectionError,
    CustosError,
    CustosForbiddenError,
    CustosRateLimitError,
    account_id,
    normalize_url,
)
from .const import (
    CONF_FALLBACK_URL,
    CONF_VEHICLES,
    CONF_WEBHOOK_SECRET,
    DEFAULT_SCAN_MINUTES,
    DOMAIN,
    LOGGER,
    MAX_SCAN_MINUTES,
    MIN_SCAN_MINUTES,
)
from .coordinator import CustosConfigEntry
from .webhook import webhook_urls

URL_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
TOKEN_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

ADDRESS_FIELDS = {
    vol.Required(CONF_URL): URL_FIELD,
    vol.Optional(CONF_FALLBACK_URL): URL_FIELD,
    vol.Required(CONF_VERIFY_SSL, default=True): BooleanSelector(),
}
TOKEN_FIELDS = {vol.Required(CONF_TOKEN): TOKEN_FIELD}


def _vehicle_selector(vehicles: list[dict[str, Any]]) -> SelectSelector:
    def label(vehicle: dict[str, Any]) -> str:
        name = f"{vehicle['marque']} {vehicle['modele']}"
        return f"{name} ({vehicle['immat']})" if vehicle.get("immat") else name

    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=v["id"], label=label(v)) for v in vehicles],
            multiple=True,
            mode=SelectSelectorMode.LIST,
        )
    )


async def _check(
    hass: HomeAssistant, user_input: Mapping[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str]]:
    """Vérifie chaque adresse séparément : configuration, véhicules, erreurs."""
    data = dict(user_input)
    data[CONF_TOKEN] = data[CONF_TOKEN].strip()
    if not data.get(CONF_FALLBACK_URL):
        data.pop(CONF_FALLBACK_URL, None)
    vehicles: list[dict[str, Any]] = []
    for field in (CONF_URL, CONF_FALLBACK_URL):
        if field not in data:
            continue
        try:
            data[field] = normalize_url(data[field])
            client = create_client(
                hass, {**data, CONF_URL: data[field], CONF_FALLBACK_URL: None}
            )
            found = await client.vehicles()
        except ValueError:
            return data, [], {field: "invalid_url"}
        except CustosConnectionError:
            return data, [], {field: "cannot_connect"}
        except CustosAuthError:
            return data, [], {"base": "invalid_auth"}
        except CustosForbiddenError:
            return data, [], {"base": "forbidden"}
        except CustosRateLimitError:
            return data, [], {"base": "rate_limited"}
        except CustosError:
            return data, [], {field: "not_custos"}
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unexpected error while checking Custos")
            return data, [], {"base": "unknown"}
        vehicles = vehicles or found
    return data, vehicles, {} if vehicles else {"base": "no_vehicles"}


def _other_account(unique_id: str | None, vehicles: list[dict[str, Any]]) -> bool:
    """Vrai si le jeton ouvre un autre compte que celui de l'entrée.

    Sans véhicule à soi, le compte n'est pas identifiable : on laisse passer.
    """
    new = account_id(vehicles)
    return bool(
        new and unique_id and not unique_id.startswith("token_") and new != unique_id
    )


class CustosConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ajout d'un compte Custos."""

    VERSION = 1

    def __init__(self) -> None:
        """Prépare l'état entre les deux écrans."""
        self._data: dict[str, Any] = {}
        self._vehicles: list[dict[str, Any]] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: CustosConfigEntry) -> CustosOptionsFlow:
        """Écran d'options."""
        return CustosOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Adresse et jeton."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data, vehicles, errors = await _check(self.hass, user_input)
            if not errors:
                digest = hashlib.sha256(data[CONF_TOKEN].encode()).hexdigest()[:32]
                await self.async_set_unique_id(
                    account_id(vehicles) or f"token_{digest}"
                )
                self._abort_if_unique_id_configured()
                self._data, self._vehicles = data, vehicles
                return await self.async_step_vehicles()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({**ADDRESS_FIELDS, **TOKEN_FIELDS}), user_input
            ),
            errors=errors,
        )

    async def async_step_vehicles(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choix des véhicules à suivre."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_VEHICLES]:
                return self.async_create_entry(
                    title=_title(self._data[CONF_URL]),
                    data=self._data,
                    options={
                        CONF_VEHICLES: user_input[CONF_VEHICLES],
                        CONF_SCAN_INTERVAL: DEFAULT_SCAN_MINUTES,
                    },
                )
            errors[CONF_VEHICLES] = "select_vehicle"
        return self.async_show_form(
            step_id="vehicles",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_VEHICLES, default=[v["id"] for v in self._vehicles]
                    ): _vehicle_selector(self._vehicles)
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Jeton révoqué."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Nouveau jeton."""
        entry = self._get_reauth_entry()
        return await self._update(entry, "reauth_confirm", TOKEN_FIELDS, user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Nouvelles adresses."""
        entry = self._get_reconfigure_entry()
        return await self._update(entry, "reconfigure", ADDRESS_FIELDS, user_input)

    async def _update(
        self,
        entry: CustosConfigEntry,
        step_id: str,
        fields: dict[Any, Any],
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Remplace les champs affichés, après vérification du compte."""
        errors: dict[str, str] = {}
        names = {str(field) for field in fields}
        if user_input is not None:
            # Un champ facultatif vidé doit disparaître, pas garder l'ancienne valeur
            kept = {k: v for k, v in entry.data.items() if k not in names}
            if step_id == "reauth_confirm":
                # Une adresse en panne ne doit pas empêcher de changer le jeton
                errors, vehicles, data = await self._check_token({**kept, **user_input})
            else:
                data, vehicles, errors = await _check(self.hass, {**kept, **user_input})
            if not errors:
                if _other_account(entry.unique_id, vehicles):
                    return self.async_abort(reason="wrong_account")
                return self.async_update_reload_and_abort(entry, data=data)
        suggested = user_input or {
            k: v for k, v in entry.data.items() if k != CONF_TOKEN
        }
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), suggested
            ),
            errors=errors,
        )

    async def _check_token(
        self, merged: dict[str, Any]
    ) -> tuple[dict[str, str], list[dict[str, Any]], dict[str, Any]]:
        """Vérifie le jeton sur la première adresse qui répond."""
        data, vehicles, errors = await _check(
            self.hass, {k: v for k, v in merged.items() if k != CONF_FALLBACK_URL}
        )
        fallback = merged.get(CONF_FALLBACK_URL)
        if errors.get(CONF_URL) == "cannot_connect" and fallback:
            data, vehicles, errors = await _check(
                self.hass,
                {**merged, CONF_URL: fallback, CONF_FALLBACK_URL: None},
            )
        if CONF_URL in errors:
            errors = {"base": errors[CONF_URL]}
        return errors, vehicles, {**merged, CONF_TOKEN: data[CONF_TOKEN]}


def _title(url: str) -> str:
    """Titre de l'entrée : l'hôte de Custos."""
    return f"Custos ({url.split('://', 1)[1]})"


class CustosOptionsFlow(OptionsFlowWithReload):
    """Véhicules suivis, fréquence de lecture et webhook."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Écran unique."""
        entry: CustosConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        vehicles = entry.runtime_data.available
        ids = {v["id"] for v in vehicles}
        errors: dict[str, str] = {}
        if user_input is not None:
            secret = user_input.get(CONF_WEBHOOK_SECRET, "").strip()
            if not user_input[CONF_VEHICLES]:
                errors[CONF_VEHICLES] = "select_vehicle"
            if secret and not secret.startswith("whsec_"):
                errors[CONF_WEBHOOK_SECRET] = "invalid_secret"
            if not errors:
                options = {
                    CONF_VEHICLES: user_input[CONF_VEHICLES],
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                }
                if secret:
                    options[CONF_WEBHOOK_SECRET] = secret
                return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_VEHICLES,
                        default=[v for v in entry.options[CONF_VEHICLES] if v in ids],
                    ): _vehicle_selector(vehicles),
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_MINUTES
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_MINUTES,
                            max=MAX_SCAN_MINUTES,
                            step=1,
                            unit_of_measurement="min",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_WEBHOOK_SECRET,
                        description={
                            "suggested_value": entry.options.get(CONF_WEBHOOK_SECRET)
                        },
                    ): TOKEN_FIELD,
                }
            ),
            errors=errors,
            description_placeholders={
                "urls": "\n".join(
                    f"- `{url}`"
                    for url in webhook_urls(self.hass, entry.data[CONF_WEBHOOK_ID])
                )
            },
        )
