import asyncio
import io
import json
import logging
from unittest.mock import Mock

import pytest
import structlog
from sqlalchemy import inspect

from app.db import database
from app.db.models import AlertRow, DeviceRow
from app.dependencies import get_device_repository, get_device_service
from app.logging_config import _redact_sensitive_fields, configure_logging
import app.main as app_main
from app.routes.alerts import router as alerts_router
from app.routes.devices import router as devices_router
from app.services.device_service import DeviceAlreadyExistsError, DeviceNotFoundError


def test_get_session_commits_and_closes(monkeypatch) -> None:
	session = Mock()
	monkeypatch.setattr(database, "SessionLocal", lambda: session)
	session_generator = database.get_session()

	assert next(session_generator) is session
	with pytest.raises(StopIteration):
		next(session_generator)

	session.commit.assert_called_once_with()
	session.rollback.assert_not_called()
	session.close.assert_called_once_with()


def test_get_session_rolls_back_and_closes_on_exception(monkeypatch) -> None:
	session = Mock()
	monkeypatch.setattr(database, "SessionLocal", lambda: session)
	session_generator = database.get_session()

	assert next(session_generator) is session
	with pytest.raises(RuntimeError, match="request failed"):
		session_generator.throw(RuntimeError("request failed"))

	session.commit.assert_not_called()
	session.rollback.assert_called_once_with()
	session.close.assert_called_once_with()


def test_rows_match_existing_schema_fields() -> None:
	assert list(DeviceRow.__table__.columns.keys()) == [
		"device_id",
		"name",
		"device_type",
		"ip_address",
		"status",
	]
	assert list(AlertRow.__table__.columns.keys()) == [
		"id",
		"device_id",
		"message",
		"timestamp",
	]


def test_repository_dependency_uses_injected_session() -> None:
	session = Mock()
	repository = get_device_repository(session)
	service = get_device_service(repository)

	assert repository.__class__.__name__ == "SQLAlchemyDeviceRepository"
	assert repository._session is session
	assert service._repository is repository


def test_startup_creates_tables_and_device_routes_use_function_scoped_session(
	database_engine, monkeypatch
) -> None:
	monkeypatch.setattr(app_main, "engine", database_engine)
	configure = Mock()
	monkeypatch.setattr(app_main, "configure_logging", configure)

	async def start_app() -> set[str]:
		async with app_main.lifespan(app_main.app):
			return set(inspect(database_engine).get_table_names())

	tables = asyncio.run(start_app())
	configure.assert_called_once_with()
	assert {"devices", "alerts"}.issubset(tables)

	api_routes = [
		*devices_router.routes,
		*alerts_router.routes,
	]
	for route in api_routes:
		assert any(
			dependency.call is database.get_session and dependency.scope == "function"
			for dependency in _dependency_tree(route.dependant)
		)


def test_logging_configuration_is_idempotent_and_preserves_uvicorn(monkeypatch) -> None:
	root_logger = logging.getLogger()
	app_logger = logging.getLogger("app")
	uvicorn_logger = logging.getLogger("uvicorn.error")
	uvicorn_handler = logging.NullHandler()
	monkeypatch.setattr(root_logger, "handlers", [])
	monkeypatch.setattr(app_logger, "handlers", [])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
	monkeypatch.setattr(uvicorn_logger, "handlers", [uvicorn_handler])

	configure_logging()
	app_handler = app_logger.handlers[0]
	configure_logging()

	assert app_logger.level == logging.INFO
	assert not app_logger.propagate
	assert app_logger.handlers == [app_handler]
	assert root_logger.handlers == []
	assert uvicorn_logger.handlers == [uvicorn_handler]
	app_handler.close()


def test_logging_configuration_preserves_root_handlers(monkeypatch) -> None:
	root_logger = logging.getLogger()
	app_logger = logging.getLogger("app")
	root_handler = logging.NullHandler()
	monkeypatch.setattr(root_logger, "handlers", [root_handler])
	monkeypatch.setattr(app_logger, "handlers", [])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)

	configure_logging()

	assert root_logger.handlers == [root_handler]
	assert len(app_logger.handlers) == 1
	assert not app_logger.propagate
	assert app_logger.level == logging.INFO
	app_logger.handlers[0].close()


def test_logging_emits_one_json_line_and_excludes_sensitive_context(monkeypatch, capsys) -> None:
	root_logger = logging.getLogger()
	app_logger = logging.getLogger("app")
	root_output = io.StringIO()
	monkeypatch.setattr(root_logger, "handlers", [logging.StreamHandler(root_output)])
	monkeypatch.setattr(app_logger, "handlers", [])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)

	configure_logging()
	configure_logging()
	structlog.contextvars.bind_contextvars(token="secret", request_body="private")
	try:
		structlog.get_logger("app.test").info("device_registered", device_id="fingerprint")
	finally:
		structlog.contextvars.clear_contextvars()
		app_logger.handlers[0].close()

	output = capsys.readouterr().err.splitlines()
	assert len(output) == 1
	event = json.loads(output[0])
	assert set(event) == {"event", "level", "timestamp", "device_id", "token"}
	assert event["event"] == "device_registered"
	assert event["device_id"] == "fingerprint"
	assert event["token"] == "***"
	assert root_output.getvalue() == ""
	assert "secret" not in output[0]
	assert "private" not in output[0]


@pytest.mark.parametrize("field", ["password", "TOKEN", "Api_Key", "Authorization", "SeCrEt"])
def test_redaction_is_case_insensitive_and_matches_exact_names(field) -> None:
	event = {field: "DEMO-DO-NOT-USE", "device_id": "RTR-TEST", "token_count": 3}

	assert _redact_sensitive_fields(None, "info", event) == {
		field: "***", "device_id": "RTR-TEST", "token_count": 3,
	}


def test_fake_token_is_redacted_in_json_output(monkeypatch, caplog) -> None:
	app_logger = logging.getLogger("app")
	monkeypatch.setattr(app_logger, "handlers", [caplog.handler])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
	configure_logging()

	structlog.get_logger("app.test").info(
		"redaction_test", token="DEMO-DO-NOT-USE", device_id="RTR-TEST"
	)

	assert len(caplog.records) == 1
	event = json.loads(caplog.records[0].getMessage())
	assert event["token"] == "***"
	assert event["device_id"] == "RTR-TEST"
	assert "DEMO-DO-NOT-USE" not in caplog.text


def test_device_exception_handlers_preserve_status_and_detail() -> None:
	not_found = asyncio.run(
		app_main.device_not_found_handler(None, DeviceNotFoundError("missing"))
	)
	already_exists = asyncio.run(
		app_main.device_already_exists_handler(None, DeviceAlreadyExistsError("duplicate"))
	)

	assert not_found.status_code == 404
	assert not_found.body == b'{"detail":"missing"}'
	assert already_exists.status_code == 409
	assert already_exists.body == b'{"detail":"duplicate"}'


def _dependency_tree(dependant):
	yield dependant
	for child in dependant.dependencies:
		yield from _dependency_tree(child)