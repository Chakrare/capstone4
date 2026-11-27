import asyncio

import pytest

from app.models import DeviceCreate
from app.repositories.device_repository import InMemoryDeviceRepository
from app.routes.devices import probe_device
from app.services.device_service import DeviceNotFoundError, DeviceService


def test_probe_is_simulated_and_does_not_change_device_or_alerts() -> None:
    repository = InMemoryDeviceRepository()
    service = DeviceService(repository)
    service.register(
        DeviceCreate(
            device_id="router-01",
            name="Main router",
            device_type="router",
            ip_address="192.168.1.10",
            status="offline",
        )
    )

    result = asyncio.run(probe_device("router-01", service))

    assert result == {
        "device_id": "router-01",
        "reachable": True,
        "simulated": True,
    }
    assert service.get_device("router-01").status == "offline"
    assert repository.list_alerts() == []


def test_probe_missing_device_raises_device_not_found() -> None:
    service = DeviceService(InMemoryDeviceRepository())

    with pytest.raises(DeviceNotFoundError):
        asyncio.run(probe_device("missing-device", service))
