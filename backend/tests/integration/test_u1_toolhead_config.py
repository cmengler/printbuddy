"""Assign Spool and Configure Toolhead write a Snapmaker U1 toolhead, and leave CFS alone."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.spool import Spool

SAMPLE_SPOOL = {
    "id": 10,
    "filament": {
        "id": 1,
        "name": "PLA Basic",
        "material": "PLA",
        "color_hex": "FF0000",
        "weight": 1000,
        "vendor": {"id": 1, "name": "Test Brand"},
    },
    "remaining_weight": 800.0,
    "used_weight": 200.0,
    "location": None,
    "archived": False,
    "extra": {},
}


@pytest.fixture
async def spool_factory(db_session: AsyncSession):
    _counter = [0]

    async def _create_spool(**kwargs):
        _counter[0] += 1
        defaults = {
            "material": "PLA",
            "subtype": "Basic",
            "brand": "Bambu",
            "color_name": "Red",
            "rgba": "FF0000FF",
            "label_weight": 1000,
            "weight_used": 0,
        }
        defaults.update(kwargs)
        spool = Spool(**defaults)
        db_session.add(spool)
        await db_session.commit()
        await db_session.refresh(spool)
        return spool

    return _create_spool


def _printer_manager(status_state="IDLE", raw_data=None):
    manager = MagicMock()
    status = MagicMock()
    status.state = status_state
    status.raw_data = raw_data if raw_data is not None else {"ams": []}
    client = MagicMock()
    client.set_print_filament_config.return_value = True
    client.last_error = None
    manager.get_status.return_value = status
    manager.get_client.return_value = client
    return manager, client


class TestU1ToolheadConfig:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_assign_spool_writes_the_toolhead(self, async_client: AsyncClient, printer_factory, spool_factory):
        printer = await printer_factory(model="Snapmaker U1", provider="moonraker")
        spool = await spool_factory(material="PLA", subtype="Matte", brand="Bambu", rgba="FF0000FF")
        manager, client = _printer_manager()

        with patch("backend.app.services.printer_manager.printer_manager", manager):
            response = await async_client.post(
                "/api/v1/inventory/assignments",
                json={"spool_id": spool.id, "printer_id": printer.id, "ams_id": 0, "tray_id": 1},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["configured"] is True
        assert body["pending_config"] is False
        client.set_print_filament_config.assert_called_once_with(1, "Bambu", "PLA", "Matte", "FF0000FF")
        client.ams_set_filament_setting.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_assign_spool_skips_the_write_while_printing(
        self, async_client: AsyncClient, printer_factory, spool_factory
    ):
        printer = await printer_factory(model="Snapmaker U1", provider="moonraker")
        spool = await spool_factory(material="PLA", subtype="Matte", brand="Bambu", rgba="FF0000FF")
        manager, client = _printer_manager("RUNNING")

        with patch("backend.app.services.printer_manager.printer_manager", manager):
            response = await async_client.post(
                "/api/v1/inventory/assignments",
                json={"spool_id": spool.id, "printer_id": printer.id, "ams_id": 0, "tray_id": 0},
            )

        assert response.status_code == 200
        assert response.json()["configured"] is False
        assert response.json()["pending_config"] is True
        client.set_print_filament_config.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_cfs_assign_does_not_write_a_toolhead(
        self, async_client: AsyncClient, printer_factory, spool_factory
    ):
        printer = await printer_factory(model="K2 Plus", provider="moonraker")
        spool = await spool_factory(material="PLA", subtype="Basic", brand="Generic", rgba="FFFFFFFF")
        manager, client = _printer_manager(
            raw_data={"ams": [{"id": 0, "module_type": "cfs", "tray": [{"id": 0, "tray_type": "PLA", "state": 11}]}]}
        )

        with patch("backend.app.services.printer_manager.printer_manager", manager):
            response = await async_client.post(
                "/api/v1/inventory/assignments",
                json={"spool_id": spool.id, "printer_id": printer.id, "ams_id": 0, "tray_id": 0},
            )

        assert response.status_code == 200
        client.set_print_filament_config.assert_not_called()
        client.ams_set_filament_setting.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_toolhead_routes_to_moonraker(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(model="Snapmaker U1", provider="moonraker")
        manager, client = _printer_manager()

        with patch("backend.app.services.printer_manager.printer_manager", manager):
            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/0/2/configure",
                params={
                    "tray_info_idx": "GFA01",
                    "tray_type": "PLA",
                    "tray_sub_brands": "Matte",
                    "tray_color": "FF0000FF",
                    "nozzle_temp_min": 190,
                    "nozzle_temp_max": 230,
                    "vendor": "Bambu",
                    "subtype": "Matte",
                },
            )

        assert response.status_code == 200
        assert response.json()["success"] is True
        client.set_print_filament_config.assert_called_once_with(2, "Bambu", "PLA", "Matte", "FF0000FF")
        client.ams_set_filament_setting.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_toolhead_is_refused_while_printing(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(model="Snapmaker U1", provider="moonraker")
        manager, client = _printer_manager("RUNNING")

        with patch("backend.app.services.printer_manager.printer_manager", manager):
            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/0/0/configure",
                params={
                    "tray_info_idx": "",
                    "tray_type": "PLA",
                    "tray_sub_brands": "Matte",
                    "tray_color": "FF0000FF",
                    "nozzle_temp_min": 0,
                    "nozzle_temp_max": 0,
                    "vendor": "Bambu",
                    "subtype": "Matte",
                },
            )

        assert response.status_code == 409
        client.set_print_filament_config.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_spoolman_assign_writes_the_toolhead_and_skips_bambu_mqtt(
        self, async_client: AsyncClient, db_session
    ):
        from backend.app.models.printer import Printer
        from backend.app.models.settings import Settings

        db_session.add(Settings(key="spoolman_enabled", value="true"))
        db_session.add(Settings(key="spoolman_url", value="http://localhost:7912"))
        db_session.add(Settings(key="spoolman_sync_location", value="false"))
        printer = Printer(
            name="U1",
            serial_number="U1SLOT0001",
            ip_address="192.168.1.50",
            access_code="12345678",
            model="Snapmaker U1",
            provider="moonraker",
        )
        db_session.add(printer)
        await db_session.commit()
        await db_session.refresh(printer)

        spoolman = MagicMock()
        spoolman.get_spool = AsyncMock(return_value=SAMPLE_SPOOL)
        spoolman.get_spools = AsyncMock(return_value=[])
        manager, client = _printer_manager()

        with (
            patch("backend.app.api.routes.spoolman_inventory._get_client", AsyncMock(return_value=spoolman)),
            patch("backend.app.services.printer_manager.printer_manager", manager),
        ):
            response = await async_client.post(
                "/api/v1/spoolman/inventory/slot-assignments",
                json={"spoolman_spool_id": 10, "printer_id": printer.id, "ams_id": 0, "tray_id": 0},
            )

        assert response.status_code == 200
        client.set_print_filament_config.assert_called_once_with(0, "Test Brand", "PLA", "Basic", "FF0000FF")
        client.ams_set_filament_setting.assert_not_called()
