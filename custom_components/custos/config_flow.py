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
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_URL,
    CONF_VERIFY_SSL,
    CONF_WEBHOOK_ID,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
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
from homeassistant.util.unit_conversion import EnergyConverter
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
from .charging import (
    ENTITY,
    FIXED,
    GROUPINGS,
    MONTH,
    PEAK,
    TARIFFS,
    parse_periods,
)
from .const import (
    CONF_AUTOMATIC,
    CONF_CHARGING,
    CONF_ENERGY_ENTITY,
    CONF_FALLBACK_URL,
    CONF_GROUPING,
    CONF_OFF_PEAK_PERIODS,
    CONF_OFF_PEAK_PRICE,
    CONF_PEAK_PRICE,
    CONF_PRICE,
    CONF_PRICE_ENTITY,
    CONF_TARIFF,
    CONF_VEHICLE,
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

PRICE_FIELD = NumberSelector(
    NumberSelectorConfig(min=0, max=100, step="any", mode=NumberSelectorMode.BOX)
)
TARIFF_FIELDS = {
    FIXED: {vol.Required(CONF_PRICE): PRICE_FIELD},
    PEAK: {
        vol.Required(CONF_PEAK_PRICE): PRICE_FIELD,
        vol.Required(CONF_OFF_PEAK_PRICE): PRICE_FIELD,
        vol.Required(CONF_OFF_PEAK_PERIODS): TextSelector(),
    },
    ENTITY: {
        vol.Required(CONF_PRICE_ENTITY): EntitySelector(
            EntitySelectorConfig(domain=["sensor", "input_number", "number"])
        )
    },
}

ADDRESS_FIELDS = {
    vol.Required(CONF_URL): URL_FIELD,
    vol.Optional(CONF_FALLBACK_URL): URL_FIELD,
    vol.Required(CONF_VERIFY_SSL, default=True): BooleanSelector(),
}
TOKEN_FIELDS = {vol.Required(CONF_TOKEN): TOKEN_FIELD}


def _vehicle_selector(
    vehicles: list[dict[str, Any]], multiple: bool = True
) -> SelectSelector:
    def label(vehicle: dict[str, Any]) -> str:
        name = f"{vehicle['marque']} {vehicle['modele']}"
        return f"{name} ({vehicle['immat']})" if vehicle.get("immat") else name

    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=v["id"], label=label(v)) for v in vehicles],
            multiple=multiple,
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
    """Véhicules suivis, fréquence de lecture, webhook et recharges."""

    def __init__(self) -> None:
        """Prépare l'état entre les écrans des recharges."""
        self._vehicle_id = ""
        self._charging: dict[str, Any] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Menu, si un véhicule suivi peut se recharger."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        if not self._chargeable():
            return await self.async_step_general()
        return self.async_show_menu(
            step_id="init", menu_options=["general", "charging"]
        )

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Véhicules, fréquence et webhook."""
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
                if CONF_CHARGING in entry.options:
                    options[CONF_CHARGING] = entry.options[CONF_CHARGING]
                return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id="general",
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

    def _chargeable(self) -> list[dict[str, Any]]:
        """Véhicules suivis qui se rechargent et où la saisie est permise."""
        return [
            data.vehicle
            for data in self.config_entry.runtime_data.data.values()
            if data.charges and data.permissions.get("canWrite") is not False
        ]

    async def async_step_charging(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Véhicule dont on règle les recharges ; passé s'il n'y en a qu'un."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        vehicles = self._chargeable()
        if user_input is None and len(vehicles) == 1:
            user_input = {CONF_VEHICLE: vehicles[0]["id"]}
        if user_input is not None:
            self._vehicle_id = user_input[CONF_VEHICLE]
            return await self.async_step_charging_settings()
        return self.async_show_form(
            step_id="charging",
            data_schema=vol.Schema(
                {vol.Required(CONF_VEHICLE): _vehicle_selector(vehicles, False)}
            ),
        )

    def _current(self) -> dict[str, Any]:
        """Réglages déjà enregistrés pour ce véhicule."""
        return self.config_entry.options.get(CONF_CHARGING, {}).get(
            self._vehicle_id, {}
        )

    def _save_charging(self, config: dict[str, Any] | None) -> ConfigFlowResult:
        """Enregistre ou retire le suivi de ce véhicule."""
        options = dict(self.config_entry.options)
        charging = dict(options.pop(CONF_CHARGING, {}))
        charging.pop(self._vehicle_id, None)
        if config:
            charging[self._vehicle_id] = config
        if charging:
            options[CONF_CHARGING] = charging
        return self.async_create_entry(data=options)

    def _energy_error(self, entity_id: str) -> str | None:
        """Refuse ce qui n'est pas un compteur."""
        registered = er.async_get(self.hass).async_get(entity_id)
        if registered and registered.platform == DOMAIN:
            return "own_entity"
        state = self.hass.states.get(entity_id)
        unit = state and state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        # Une prise débranchée n'a parfois plus d'unité : acceptée
        if unit and unit not in EnergyConverter.VALID_UNITS:
            return "not_energy"
        return None

    async def async_step_charging_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Compteur, regroupement et mode d'envoi."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (entity_id := user_input.get(CONF_ENERGY_ENTITY)):
                return self._save_charging(None)
            if error := self._energy_error(entity_id):
                errors[CONF_ENERGY_ENTITY] = error
            else:
                self._charging = user_input
                return await self._tariff_step(user_input[CONF_TARIFF])
        schema = vol.Schema(
            {
                vol.Optional(CONF_ENERGY_ENTITY): EntitySelector(
                    EntitySelectorConfig(domain="sensor", device_class="energy")
                ),
                vol.Required(CONF_GROUPING, default=MONTH): _choice(
                    CONF_GROUPING, GROUPINGS
                ),
                vol.Required(CONF_AUTOMATIC, default=False): BooleanSelector(),
                vol.Required(CONF_TARIFF, default=FIXED): _choice(CONF_TARIFF, TARIFFS),
            }
        )
        data = self.config_entry.runtime_data.data[self._vehicle_id].vehicle
        return self.async_show_form(
            step_id="charging_settings",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self._current()
            ),
            errors=errors,
            description_placeholders={"vehicle": f"{data['marque']} {data['modele']}"},
        )

    async def async_step_charging_fixed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prix unique."""
        return await self._tariff_step(FIXED, user_input)

    async def async_step_charging_peak(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Heures pleines et heures creuses."""
        return await self._tariff_step(PEAK, user_input)

    async def async_step_charging_entity(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prix donné par une entité."""
        return await self._tariff_step(ENTITY, user_input)

    async def _tariff_step(
        self, tariff: str, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                if tariff == PEAK:
                    parse_periods(user_input[CONF_OFF_PEAK_PERIODS])
                return self._save_charging({**self._charging, **user_input})
            except ValueError:
                errors[CONF_OFF_PEAK_PERIODS] = "invalid_periods"
        data = self.config_entry.runtime_data.data[self._vehicle_id].vehicle
        return self.async_show_form(
            step_id=f"charging_{tariff}",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(TARIFF_FIELDS[tariff]), user_input or self._current()
            ),
            errors=errors,
            description_placeholders={"currency": data.get("devise") or "EUR"},
        )


def _choice(key: str, values: tuple[str, ...]) -> SelectSelector:
    """Liste de choix traduits."""
    return SelectSelector(
        SelectSelectorConfig(
            options=list(values), translation_key=key, mode=SelectSelectorMode.LIST
        )
    )
