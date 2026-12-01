import io
import json
import logging
import uuid
from collections.abc import Iterator
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.main as app_main
from app.db.database import get_session
from app.db.models import AlertRow, DeviceRow
from app.repositories.sqlalchemy_device_repository import SQLAlchemyDeviceRepository


@pytest.fixture
def log_output() -> io.StringIO:
	return io.StringIO()


@pytest.fixture
def client(database_engine, database_session_factory, monkeypatch, log_output) -> Iterator[TestClient]:
	app = app_main.app
	previous_overrides = app.dependency_overrides.copy()
	app_logger = logging.getLogger("app")
	monkeypatch.setattr(app_main, "engine", database_engine)
	monkeypatch.setattr(app_logger, "handlers", [logging.StreamHandler(log_output)])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)

	def override_get_session() -> Iterator[Session]:
		session = database_session_factory()
		try:
			yield session
			session.commit()
		except Exception:
			session.rollback()
			raise
		finally:
			session.close()

	app.dependency_overrides[get_session] = override_get_session
	try:
		with TestClient(app) as test_client:
			yield test_client
	finally:
		app.dependency_overrides.clear()
		app.dependency_overrides.update(previous_overrides)
		for handler in app_logger.handlers:
			handler.close()


@pytest.mark.parametrize("incoming_id", [None, "client-123_ID", "invalid.id", "a" * 65])
def test_request_ids_and_rendered_json(client: TestClient, log_output, incoming_id) -> None:
	headers = {} if incoming_id is None else {"X-Request-ID": incoming_id}
	response = client.get("/health?token=DEMO-DO-NOT-USE", headers=headers)

	assert response.status_code == 200
	assert response.json() == {"status": "ok"}
	request_id = response.headers["X-Request-ID"]
	if incoming_id == "client-123_ID":
		assert request_id == incoming_id
	else:
		generated = uuid.UUID(hex=request_id)
		assert generated.version == 4
		assert generated.hex == request_id
		assert request_id != incoming_id

	output = log_output.getvalue()
	events = [json.loads(line) for line in output.splitlines()]
	assert len(events) == 1
	event = events[0]
	assert event["event"] == "request_completed"
	assert event["level"] == "info"
	assert datetime.fromisoformat(event["timestamp"]).utcoffset().total_seconds() == 0
	assert event["request_id"] == request_id
	assert event["path"] == "/health"
	assert "DEMO-DO-NOT-USE" not in output


def test_registration_status_and_alert_persist_in_sqlite(
	client: TestClient, database_session_factory: sessionmaker[Session], log_output
) -> None:
	device = {
		"device_id": "router-01", "name": "Main router", "device_type": "router",
		"ip_address": "192.168.1.10", "status": "online",
	}
	registered = client.post("/devices", json=device, headers={"X-Request-ID": "register-1"})
	assert registered.status_code == 201
	assert registered.json() == device

	updated = client.patch(
		"/devices/router-01/status", json={"status": "offline"},
		headers={"X-Request-ID": "status-1"},
	)
	assert updated.status_code == 200
	assert updated.json() == {**device, "status": "offline"}
	assert client.patch("/devices/router-01/status", json={"status": "offline"}).status_code == 200

	response = client.get("/alerts")
	assert response.status_code == 200
	alerts = response.json()
	assert len(alerts) == 1
	assert set(alerts[0]) == {"device_id", "message", "timestamp"}
	assert alerts[0]["device_id"] == "router-01"
	with database_session_factory() as session:
		persisted_alerts = session.scalars(select(AlertRow)).all()
		assert len(persisted_alerts) == 1
		assert persisted_alerts[0].device_id == "router-01"
		assert session.get(DeviceRow, "router-01").status == "offline"

	events = [json.loads(line) for line in log_output.getvalue().splitlines()]
	assert [(event["event"], event["request_id"]) for event in events if event["event"] != "request_completed"] == [
		("device_registration_requested", "register-1"),
		("device_registered", "register-1"),
		("device_status_changed", "status-1"),
		("offline_alert_created", "status-1"),
	]


def test_domain_errors_preserve_responses(client: TestClient) -> None:
	device = {
		"device_id": "router-01", "name": "Main router", "device_type": "router",
		"ip_address": "192.168.1.10", "status": "online",
	}
	assert client.post("/devices", json=device).status_code == 201
	duplicate = client.post("/devices", json=device)
	assert duplicate.status_code == 409
	assert duplicate.json() == {"detail": "Device 'router-01' already exists"}
	missing = client.get("/devices/missing")
	assert missing.status_code == 404
	assert missing.json() == {"detail": "Device 'missing' was not found"}


def test_failed_request_rolls_back_sqlite_session(
	client: TestClient, database_session_factory: sessionmaker[Session], monkeypatch
) -> None:
	original_add = SQLAlchemyDeviceRepository.add_device

	def fail_after_flush(repository, device):
		original_add(repository, device)
		repository._session.flush()
		raise RuntimeError("simulated failure")

	monkeypatch.setattr(SQLAlchemyDeviceRepository, "add_device", fail_after_flush)
	with pytest.raises(RuntimeError, match="simulated failure"):
		client.post("/devices", json={
			"device_id": "rollback-01", "name": "Test router", "device_type": "router",
			"ip_address": "192.168.1.10", "status": "online",
		})
	with database_session_factory() as session:
		assert session.get(DeviceRow, "rollback-01") is None