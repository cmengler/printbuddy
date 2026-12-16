"""Snapmaker U1 filament identity and the Moonraker command that writes it."""

import httpx
import pytest

from backend.app.services.printer_providers.moonraker import (
    MoonrakerPrinterClient,
    set_print_filament_config_script,
)
from backend.app.services.u1_filament import u1_filament_identity


def test_identity_uses_the_spool_fields_and_fills_the_required_blanks():
    filled = u1_filament_identity(brand="Bambu", material="PLA", subtype="Matte", rgba="ff0000")
    assert filled == {"vendor": "Bambu", "type": "PLA", "subtype": "Matte", "color": "FF0000FF"}

    blank = u1_filament_identity(brand="  ", material="", subtype=None, rgba=None)
    assert blank["vendor"] == "Generic"
    assert blank["type"] == "PLA"
    assert blank["subtype"] == "Basic"
    assert blank["color"] == "FFFFFFFF"


def test_script_quotes_a_brand_with_a_space_and_normalizes_color():
    script = set_print_filament_config_script(1, "Bambu Lab", "PLA", "Matte", "ff0000")
    assert script == (
        'SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=1 VENDOR="Bambu Lab" '
        'FILAMENT_TYPE="PLA" FILAMENT_SUBTYPE="Matte" FILAMENT_COLOR_RGBA=FF0000FF FORCE=1 SAVE=1'
    )


def test_script_refuses_a_value_klipper_would_cut():
    with pytest.raises(ValueError):
        set_print_filament_config_script(0, "Bambu #1", "PLA", "Matte", "FF0000FF")


def test_client_posts_the_script_and_keeps_a_firmware_refusal():
    client = MoonrakerPrinterClient("http://snapmaker-u1.local:7125", printer_model="Snapmaker U1")
    posted: list[dict] = []

    def _post(path, payload):
        assert path == "printer/gcode/script"
        posted.append(payload)
        return {}

    client._post = _post
    client.request_status_update = lambda: True

    assert client.set_print_filament_config(0, "Bambu", "PLA", "Matte", "FF0000FF") is True
    assert 'VENDOR="Bambu"' in posted[0]["script"]
    assert "FILAMENT_COLOR_RGBA=FF0000FF" in posted[0]["script"]

    request = httpx.Request("POST", "http://snapmaker-u1.local:7125/printer/gcode/script")
    response = httpx.Response(400, json={"error": {"message": "official filament"}}, request=request)

    def _refuse(path, payload):
        raise httpx.HTTPStatusError("refused", request=request, response=response)

    client._post = _refuse
    assert client.set_print_filament_config(0, "Bambu#", "PLA", "Matte", "FF0000FF") is False
    assert client.last_error == "Filament value cannot contain #, *, or ;"
    assert client.set_print_filament_config(0, "Bambu", "PLA", "Matte", "FF0000FF") is False
    assert client.last_error == "official filament"
