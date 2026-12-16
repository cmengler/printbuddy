"""Snapmaker U1 toolhead filament identity and the Moonraker write.

A U1 toolhead stores vendor, type, subtype, and color. It does not store a
Bambu filament id or a K-profile index. Assign Spool and Configure Toolhead
both build that identity and send it with SET_PRINT_FILAMENT_CONFIG.
"""

from __future__ import annotations

import logging

from backend.app.services.bambu_mqtt import wire_tray_color
from backend.app.services.printer_manager import PrinterManager
from backend.app.utils.filament_types import printer_filament_type

logger = logging.getLogger(__name__)

_FALLBACK_VENDOR = "Generic"
_FALLBACK_SUBTYPE = "Basic"
_FALLBACK_COLOR = "FFFFFFFF"


def is_snapmaker_u1(model: str | None) -> bool:
    return (model or "").strip().lower() == "snapmaker u1"


def u1_filament_color(rgba: str | None) -> str:
    """RRGGBBAA uppercase hex. A missing color is the firmware's unset white."""
    color = wire_tray_color(rgba)
    if len(color) == 6:
        color = f"{color}FF"
    if len(color) == 8 and all(char in "0123456789ABCDEF" for char in color):
        return color
    return _FALLBACK_COLOR


def u1_filament_identity(
    *,
    brand: str | None,
    material: str | None,
    subtype: str | None,
    rgba: str | None,
) -> dict[str, str]:
    """The four strings a U1 toolhead stores, taken from a spool as stored.

    An empty brand becomes Generic and an empty subtype becomes Basic: the
    firmware rejects the command unless vendor, type, and subtype are all set.
    """
    filament_type = printer_filament_type(material) or (material or "").strip() or "PLA"
    return {
        "vendor": (brand or "").strip() or _FALLBACK_VENDOR,
        "type": filament_type,
        "subtype": (subtype or "").strip() or _FALLBACK_SUBTYPE,
        "color": u1_filament_color(rgba),
    }


def apply_u1_toolhead_config(
    printer_id: int,
    extruder: int,
    *,
    vendor: str,
    filament_type: str,
    subtype: str,
    color: str,
) -> tuple[bool, str | None]:
    """Write one toolhead. Returns (sent, reason).

    ``reason`` is ``"printing"`` when a running print blocked the command.
    The assignment is still saved by the caller; nothing is sent.
    """
    from backend.app.services.printer_manager import printer_manager

    status = printer_manager.get_status(printer_id)
    state = getattr(status, "state", None) if status is not None else None
    if isinstance(state, str) and state in PrinterManager.ACTIVE_PRINT_STATES:
        return False, "printing"

    client = printer_manager.get_client(printer_id)
    setter = getattr(client, "set_print_filament_config", None) if client is not None else None
    if setter is None:
        return False, "Printer not connected"

    ok = setter(extruder, vendor, filament_type, subtype, color)
    if ok:
        return True, None
    return False, getattr(client, "last_error", None) or "Failed to configure toolhead"
