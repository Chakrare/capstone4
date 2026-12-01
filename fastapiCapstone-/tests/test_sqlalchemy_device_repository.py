from datetime import datetime, timezone
from ipaddress import IPv4Address

import pytest
from sqlalchemy.orm import Session

from app.db import database
from app.db.database import Base
from app.models import AlertResponse, DeviceCreate, DeviceResponse, StatusUpdate
from app.repositories.sqlalchemy_device_repository import SQLAlchemyDeviceRepository
from app.services.device_service import (
	DeviceAlreadyExistsError,
	DeviceNotFoundError,
	DeviceService,
)


@pytest.fixture
def repository(database_session: Session) -> SQLAlchemyDeviceRepository:
	return SQLAlchemyDeviceRepository(database_session)


def make_device(status: str = "online") -> DeviceResponse:
	return DeviceResponse(
		device_id="router-01",
		name="Main router",
		device_type="router",
		ip_address=IPv4Address("192.168.1.10"),
		status=status,
	)


def test_device_repository_add_list_get_and_update(
	repository, database_session: Session
) -> None:
	device = make_device()

	assert repository.add_device(device) == device
	database_session.flush()
	assert repository.get_device("router-01") == device
	assert repository.list_devices() == [device]

	updated = repository.update_status("router-01", StatusUpdate(status="offline"))
	assert updated is not None
	assert updated.status == "offline"
	assert repository.update_status("missing-device", "offline") is None

	database_session.commit()
	assert repository.get_device("router-01").status == "offline"


def test_alert_repository_round_trips_utc_timestamp(
	repository, database_session: Session
) -> None:
	alert = AlertResponse(
		device_id="router-01",
		message="Device router-01 went offline.",
		timestamp=datetime(2026, 12, 1, tzinfo=timezone.utc),
	)

	assert repository.save_alert(alert) == alert
	database_session.commit()
	assert repository.list_alerts() == [alert]


def test_service_summary_counts_statuses_and_sorts_types(
	repository, database_session: Session
) -> None:
	service = DeviceService(repository)
	service.register(make_device_create("router-01", "router", "online"))
	service.register(make_device_create("switch-01", "switch", "offline"))
	service.register(make_device_create("router-02", "router", "offline"))
	database_session.flush()

	summary = service.get_device_summary()
	assert summary.total_devices == 3
	assert summary.online_count == 1
	assert summary.offline_count == 2
	assert summary.device_types == ["router", "switch"]


def test_service_duplicate_and_missing_device_errors(repository, database_session: Session) -> None:
	service = DeviceService(repository)
	service.register(make_device_create("router-01", "router", "online"))
	database_session.commit()

	with pytest.raises(DeviceAlreadyExistsError):
		service.register(make_device_create("router-01", "router", "online"))
	with pytest.raises(DeviceNotFoundError):
		service.get_device("missing-device")
	with pytest.raises(DeviceNotFoundError):
		service.update_status("missing-device", "offline")


def test_service_persists_one_alert_for_online_to_offline_transition(
	repository, database_session: Session
) -> None:
	service = DeviceService(repository)
	service.register(make_device_create("router-01", "router", "online"))
	database_session.commit()

	service.update_status("router-01", "offline")
	database_session.flush()
	service.update_status("router-01", "offline")
	database_session.flush()

	alerts = repository.list_alerts()
	assert len(alerts) == 1
	assert alerts[0].device_id == "router-01"
	assert alerts[0].timestamp.utcoffset().total_seconds() == 0


def test_device_and_alert_persist_across_separate_sessions(
	database_session_factory,
) -> None:
	with database_session_factory() as first_session:
		repository = SQLAlchemyDeviceRepository(first_session)
		repository.add_device(make_device())
		repository.save_alert(
			AlertResponse(
				device_id="router-01",
				message="Device router-01 went offline.",
				timestamp=datetime(2026, 12, 1, tzinfo=timezone.utc),
			)
	)
		first_session.commit()

	with database_session_factory() as second_session:
		repository = SQLAlchemyDeviceRepository(second_session)
		assert repository.get_device("router-01") == make_device()
		assert len(repository.list_alerts()) == 1


def test_request_dependency_rolls_back_status_and_alert_together(
	database_engine, database_session_factory, monkeypatch
) -> None:
	monkeypatch.setattr(database, "SessionLocal", database_session_factory)

	with database_session_factory() as seed_session:
		SQLAlchemyDeviceRepository(seed_session).add_device(make_device())
		seed_session.commit()

	request_dependency = database.get_session()
	request_session = next(request_dependency)
	repository = SQLAlchemyDeviceRepository(request_session)
	DeviceService(repository).update_status("router-01", "offline")
	request_session.flush()

	assert repository.get_device("router-01").status == "offline"
	assert len(repository.list_alerts()) == 1

	with pytest.raises(RuntimeError, match="abort request"):
		request_dependency.throw(RuntimeError("abort request"))

	with database_session_factory() as verification_session:
		verification_repository = SQLAlchemyDeviceRepository(verification_session)
		assert verification_repository.get_device("router-01").status == "online"
		assert verification_repository.list_alerts() == []


def make_device_create(
	device_id: str, device_type: str, status: str
) -> DeviceCreate:
	return DeviceCreate(
		device_id=device_id,
		name=f"{device_id} device",
		device_type=device_type,
		ip_address="192.168.1.10",
		status=status,
	)