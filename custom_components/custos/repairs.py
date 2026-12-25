"""Validation des recharges, dans l'écran Réparations de Home Assistant."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .tracker import ChargingTracker


class ChargingFlow(RepairsFlow):
    """Envoyer ou ignorer les recharges en attente."""

    def __init__(self, data: dict[str, Any]) -> None:
        """Retient le véhicule concerné."""
        self._entry_id: str = data["entry_id"]
        self._vehicle_id: str = data["vehicle_id"]

    def _tracker(self) -> ChargingTracker | None:
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return None
        tracker = entry.runtime_data.charging
        return tracker if self._vehicle_id in tracker.vehicles else None

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Choix."""
        if (tracker := self._tracker()) is None:
            return self.async_abort(reason="not_loaded")
        return self.async_show_menu(
            step_id="init",
            menu_options=["send", "discard"],
            description_placeholders=tracker.summary(self._vehicle_id),
        )

    async def async_step_send(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Envoie à Custos ; en cas de coupure, l'envoi reprendra tout seul."""
        if (tracker := self._tracker()) is None:
            return self.async_abort(reason="not_loaded")
        error = await tracker.async_send_now(self._vehicle_id)
        if error:
            # Terminer normalement effacerait la demande
            return self.async_abort(
                reason="rejected", description_placeholders={"message": error}
            )
        if error is not None:
            return self.async_abort(reason="postponed")
        return self.async_create_entry(data={})

    async def async_step_discard(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Abandonne ces recharges."""
        if (tracker := self._tracker()) is None:
            return self.async_abort(reason="not_loaded")
        await tracker.async_discard(self._vehicle_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Ouvre la demande choisie."""
    return ChargingFlow(data or {})
