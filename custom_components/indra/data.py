"""Runtime data the Indra integration keeps on its config entry."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry

from .coordinator import IndraDataUpdateCoordinator
from .history_coordinator import IndraHistoryCoordinator
from .reports import EnergyReports
from .sessions import SessionHistory


@dataclass
class IndraRuntimeData:
    """Objects that live as long as a loaded config entry."""

    coordinator: IndraDataUpdateCoordinator
    history: SessionHistory
    history_coordinator: IndraHistoryCoordinator
    reports: EnergyReports


type IndraConfigEntry = ConfigEntry[IndraRuntimeData]
