import hashlib
import json
import logging
from datetime import datetime

import pytest

from app.logging_config import configure_logging
from app.models import DeviceCreate
from app.repositories.device_repository import InMemoryDeviceRepository
from app.services.device_service import (
    DeviceAlreadyExistsError,
    DeviceNotFoundError,
    DeviceService,
)


@pytest.fixture
def service_and_repository(caplog, monkeypatch) -> tuple[DeviceService, InMemoryDeviceRepository]:
    app_logger = logging.getLogger("app")
    monkeypatch.setattr(app_logger, "handlers", [caplog.handler])
    monkeypatch.setattr(app_logger, "level", app_logger.level)
    monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
    configure_logging()
    repository = InMemoryDeviceRepository()
    return DeviceService(repository), repository


def make_device(device_id: str = "router-01", status: str = "online") -> DeviceCreate:
    return DeviceCreate(
        device_id=device_id,
        name="Main router",
        device_type="router",
        ip_address="192.168.1.10",
        status=status,
    )


def test_registration(service_and_repository) -> None:
    service, _ = service_and_repository

    device = service.register(make_device())

    assert device.device_id == "router-01"
    assert device.status == "online"
    assert service.get("router-01") == device
    assert service.list() == [device]


def test_registration_logs_safe_event(service_and_repository, caplog) -> None:
    service, _ = service_and_repository
    device_id = "router-01\npassword=secret"

    with caplog.at_level(logging.INFO, logger="app.services.device_service"):
        service.register(make_device(device_id))

    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.INFO
    event = json.loads(caplog.records[0].getMessage())
    assert set(event) == {"event", "level", "timestamp", "device_id"}
    assert event["event"] == "device_registered"
    assert event["level"] == "info"
    assert event["device_id"] == hashlib.sha256(device_id.encode()).hexdigest()
    assert datetime.fromisoformat(event["timestamp"]).utcoffset().total_seconds() == 0
    assert "secret" not in caplog.text


def test_missing_device_does_not_log_in_service(service_and_repository, caplog) -> None:
    service, _ = service_and_repository
    device_id = "missing\ntoken=secret"

    with caplog.at_level(logging.WARNING, logger="app.services.device_service"):
        with pytest.raises(DeviceNotFoundError):
            service.get(device_id)

    assert not caplog.records


def test_missing_device_during_status_update_does_not_log_in_service(service_and_repository, monkeypatch, caplog) -> None:
    service, repository = service_and_repository
    service.register(make_device())
    caplog.clear()
    monkeypatch.setattr(repository, "update_status", lambda device_id, status: None)

    with caplog.at_level(logging.WARNING, logger="app.services.device_service"):
        with pytest.raises(DeviceNotFoundError, match="Device 'router-01' was not found"):
            service.update_status("router-01", "offline")

    assert not caplog.records


def test_duplicate_registration_does_not_log_success(service_and_repository, caplog) -> None:
    service, _ = service_and_repository
    service.register(make_device())
    caplog.clear()

    with caplog.at_level(logging.INFO, logger="app.services.device_service"):
        with pytest.raises(DeviceAlreadyExistsError):
            service.register(make_device())

    assert not caplog.records


def test_empty_device_summary(service_and_repository) -> None:
    service, _ = service_and_repository

    summary = service.get_device_summary()

    assert summary.total_devices == 0
    assert summary.online_count == 0
    assert summary.offline_count == 0
    assert summary.device_types == []


def test_device_summary_counts_statuses_and_sorts_unique_device_types(service_and_repository) -> None:
    service, _ = service_and_repository
    service.register(make_device("router-01", "online"))
    service.register(
        DeviceCreate(
            device_id="switch-01",
            name="Core switch",
            device_type="switch",
            ip_address="192.168.1.11",
            status="offline",
        )
    )
    service.register(
        DeviceCreate(
            device_id="router-02",
            name="Backup router",
            device_type="router",
            ip_address="192.168.1.12",
            status="offline",
        )
    )

    summary = service.get_device_summary()

    assert summary.total_devices == 3
    assert summary.online_count == 1
    assert summary.offline_count == 2
    assert summary.device_types == ["router", "switch"]


def test_duplicate_registration_raises_device_already_exists(service_and_repository) -> None:
    service, _ = service_and_repository
    service.register(make_device())

    with pytest.raises(DeviceAlreadyExistsError):
        service.register(make_device())


def test_get_missing_device_raises_device_not_found(service_and_repository) -> None:
    service, _ = service_and_repository

    with pytest.raises(DeviceNotFoundError):
        service.get("missing-device")


def test_updating_missing_device_raises_device_not_found(service_and_repository) -> None:
    service, _ = service_and_repository

    with pytest.raises(DeviceNotFoundError):
        service.update_status("missing-device", "offline")


def test_initial_offline_registration_does_not_create_alert(service_and_repository) -> None:
    service, repository = service_and_repository

    service.register(make_device(status="offline"))

    assert repository.list_alerts() == []


def test_online_to_offline_creates_one_alert(service_and_repository) -> None:
    service, repository = service_and_repository
    service.register(make_device())

    updated_device = service.update_status("router-01", "offline")

    alerts = repository.list_alerts()
    assert updated_device.status == "offline"
    assert len(alerts) == 1
    assert alerts[0].device_id == "router-01"
    assert "went offline" in alerts[0].message
    assert alerts[0].timestamp.utcoffset().total_seconds() == 0


def test_repeated_offline_update_does_not_create_another_alert(service_and_repository) -> None:
    service, repository = service_and_repository
    service.register(make_device())
    service.update_status("router-01", "offline")

    service.update_status("router-01", "offline")

    assert len(repository.list_alerts()) == 1


def test_status_transition_events_follow_alert_rule(service_and_repository, caplog) -> None:
    service, repository = service_and_repository
    service.register(make_device())
    caplog.clear()

    service.update_status("router-01", "offline")
    events = [json.loads(record.getMessage()) for record in caplog.records]
    assert [event["event"] for event in events] == [
        "device_status_changed", "offline_alert_created"
    ]
    assert all(event["level"] == "info" for event in events)
    assert all(event["device_id"] == hashlib.sha256(b"router-01").hexdigest() for event in events)
    assert len(repository.list_alerts()) == 1

    caplog.clear()
    service.update_status("router-01", "offline")
    assert not caplog.records

    service.update_status("router-01", "online")
    assert [json.loads(record.getMessage())["event"] for record in caplog.records] == [
        "device_status_changed"
    ]
    assert len(repository.list_alerts()) == 1


def test_failed_alert_creation_does_not_log_success(service_and_repository, monkeypatch, caplog) -> None:
    service, repository = service_and_repository
    service.register(make_device())
    caplog.clear()

    def fail_save(alert):
        raise RuntimeError("save failed")

    monkeypatch.setattr(repository, "save_alert", fail_save)
    with pytest.raises(RuntimeError, match="save failed"):
        service.update_status("router-01", "offline")
    assert not caplog.records
