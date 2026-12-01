import asyncio
from unittest.mock import Mock

import pytest
from sqlalchemy import inspect

from app.db import database
from app.db.models import AlertRow, DeviceRow
from app.dependencies import get_device_repository, get_device_service
import app.main as app_main
from app.routes.alerts import router as alerts_router
from app.routes.devices import router as devices_router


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

	async def start_app() -> set[str]:
		async with app_main.lifespan(app_main.app):
			return set(inspect(database_engine).get_table_names())

	tables = asyncio.run(start_app())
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


def _dependency_tree(dependant):
	yield dependant
	for child in dependant.dependencies:
		yield from _dependency_tree(child)