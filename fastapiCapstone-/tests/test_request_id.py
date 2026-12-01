import asyncio
import hashlib
import json
import logging
import uuid

import pytest
import structlog
from fastapi import Request
from fastapi.responses import JSONResponse

from app.dependencies import get_device_service
from app.logging_config import configure_logging
import app.main as app_main
from app.main import app, request_id_middleware
from app.repositories.device_repository import InMemoryDeviceRepository
from app.services.device_service import DeviceService


def make_request(request_id: str | None) -> Request:
	headers = [] if request_id is None else [(b"x-request-id", request_id.encode("latin-1"))]
	return Request({"type": "http", "headers": headers, "method": "GET", "path": "/test"})


@pytest.mark.parametrize("incoming_id", ["a", "Request_123-abc", "a" * 64])
def test_valid_request_id_is_bound_returned_and_cleared(incoming_id) -> None:
	async def run_request() -> None:
		structlog.contextvars.bind_contextvars(stale="secret")

		async def call_next(request):
			assert structlog.contextvars.get_contextvars() == {"request_id": incoming_id}
			return JSONResponse({"status": "ok"}, status_code=201)

		response = await request_id_middleware(make_request(incoming_id), call_next)
		assert response.headers["X-Request-ID"] == incoming_id
		assert response.status_code == 201
		assert response.body == b'{"status":"ok"}'
		assert structlog.contextvars.get_contextvars() == {}

	asyncio.run(run_request())


@pytest.mark.parametrize("incoming_id", [None, "", "a" * 65, "bad.id", "a b", "a\nb", "\xe9"])
def test_invalid_or_missing_request_id_is_replaced(incoming_id) -> None:
	async def run_request() -> None:
		bound_id = None

		async def call_next(request):
			nonlocal bound_id
			request_id = structlog.contextvars.get_contextvars()["request_id"]
			bound_id = request_id
			assert uuid.UUID(hex=request_id, version=4).hex == request_id
			return JSONResponse({"status": "ok"})

		response = await request_id_middleware(make_request(incoming_id), call_next)
		request_id = response.headers["X-Request-ID"]
		assert request_id == bound_id
		assert uuid.UUID(hex=request_id, version=4).hex == request_id
		assert request_id != incoming_id
		assert structlog.contextvars.get_contextvars() == {}

	asyncio.run(run_request())


def test_request_context_is_cleared_when_handler_raises() -> None:
	async def run_request() -> None:
		async def call_next(request):
			assert structlog.contextvars.get_contextvars()["request_id"] == "request-1"
			raise RuntimeError("failed")

		with pytest.raises(RuntimeError, match="failed"):
			await request_id_middleware(make_request("request-1"), call_next)
		assert structlog.contextvars.get_contextvars() == {}

	asyncio.run(run_request())


def test_concurrent_requests_have_isolated_context() -> None:
	async def run_requests() -> None:
		ready = asyncio.Event()
		arrived = 0

		async def run_one(request_id):
			async def call_next(request):
				nonlocal arrived
				arrived += 1
				if arrived == 2:
					ready.set()
				await ready.wait()
				assert structlog.contextvars.get_contextvars()["request_id"] == request_id
				return JSONResponse({"status": "ok"})

			response = await request_id_middleware(make_request(request_id), call_next)
			assert response.headers["X-Request-ID"] == request_id
			assert structlog.contextvars.get_contextvars() == {}

		await asyncio.gather(run_one("first"), run_one("second"))

	asyncio.run(run_requests())


def test_request_id_is_in_structured_logs(monkeypatch, caplog) -> None:
	app_logger = logging.getLogger("app")
	monkeypatch.setattr(app_logger, "handlers", [caplog.handler])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
	configure_logging()

	async def run_request() -> None:
		async def call_next(request):
			structlog.get_logger("app.test").info("device_registered", device_id="fingerprint")
			return JSONResponse({"status": "ok"})

		await request_id_middleware(make_request("request-1"), call_next)

	asyncio.run(run_request())
	event = json.loads(caplog.records[0].getMessage())
	assert event["request_id"] == "request-1"
	assert event["device_id"] == "fingerprint"
	assert json.loads(caplog.records[1].getMessage())["event"] == "request_completed"


def test_request_duration_uses_perf_counter(monkeypatch, caplog) -> None:
	app_logger = logging.getLogger("app")
	monkeypatch.setattr(app_logger, "handlers", [caplog.handler])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
	configure_logging()
	times = iter([100.0, 100.125])
	monkeypatch.setattr(app_main.time, "perf_counter", lambda: next(times))

	async def run_request():
		async def call_next(request):
			return JSONResponse({"status": "ok"})

		await request_id_middleware(make_request("timed-1"), call_next)

	asyncio.run(run_request())
	event = json.loads(caplog.records[0].getMessage())
	assert event["duration_ms"] == 125.0
	assert event["path"] == "/test"


def test_request_id_through_fastapi_routes(monkeypatch, caplog) -> None:
	app_logger = logging.getLogger("app")
	monkeypatch.setattr(app_logger, "handlers", [caplog.handler])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
	service = DeviceService(InMemoryDeviceRepository())
	monkeypatch.setitem(
		app.dependency_overrides,
		get_device_service,
		lambda: service,
	)
	configure_logging()

	async def run_request(path, incoming_id, method="GET", body=b"", query=b""):
		messages = []
		received = False

		async def receive():
			nonlocal received
			if not received:
				received = True
				return {"type": "http.request", "body": body, "more_body": False}
			await asyncio.Event().wait()

		async def send(message):
			messages.append(message)

		scope = {
			"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
			"method": method, "scheme": "http", "path": path,
			"raw_path": path.encode(), "query_string": query, "root_path": "",
			"headers": [(b"x-request-id", incoming_id.encode()), (b"content-type", b"application/json")],
			"client": ("127.0.0.1", 1234), "server": ("test", 80),
		}
		await app(scope, receive, send)
		return messages

	async def run_requests():
		device = json.dumps({
			"device_id": "router-01", "name": "private-name", "device_type": "router",
			"ip_address": "192.168.1.10", "status": "online",
		}).encode()
		return (
			await run_request("/health", "health-1"),
			await run_request("/no-such-route", "unmatched-1", query=b"token=query-secret"),
			await run_request("/devices/missing", "bad.secret", query=b"token=query-secret"),
			await run_request("/devices", "register-1", "POST", device),
			await run_request("/devices", "duplicate-1", "POST", device),
			await run_request("/devices/router-01/status", "status-1", "PATCH", b'{"status":"offline"}'),
		)

	health, unmatched, missing, registered, duplicate, updated = asyncio.run(run_requests())
	assert health[0]["status"] == 200
	assert unmatched[0]["status"] == 404
	assert dict(health[0]["headers"])[b"x-request-id"] == b"health-1"
	assert json.loads(health[1]["body"]) == {"status": "ok"}
	assert missing[0]["status"] == 404
	assert json.loads(missing[1]["body"]) == {"detail": "Device 'missing' was not found"}
	request_id = dict(missing[0]["headers"])[b"x-request-id"].decode()
	assert uuid.UUID(hex=request_id, version=4).hex == request_id
	assert registered[0]["status"] == 201
	assert json.loads(registered[1]["body"])["device_id"] == "router-01"
	assert duplicate[0]["status"] == 409
	assert updated[0]["status"] == 200
	assert json.loads(updated[1]["body"])["status"] == "offline"
	events = [json.loads(record.getMessage()) for record in caplog.records]
	assert [event["event"] for event in events] == [
		"request_completed", "request_completed", "device_request_failed", "request_completed",
		"device_registration_requested", "device_registered", "request_completed",
		"device_registration_requested", "device_request_failed", "request_completed",
		"device_status_changed", "offline_alert_created", "request_completed",
	]
	assert [event["request_id"] for event in events] == [
		"health-1", "unmatched-1", request_id, request_id, "register-1", "register-1", "register-1",
		"duplicate-1", "duplicate-1", "duplicate-1", "status-1", "status-1", "status-1",
	]
	warnings = [event for event in events if event["level"] == "warning"]
	assert [(event["error_type"], event["device_id"]) for event in warnings] == [
		("DeviceNotFoundError", hashlib.sha256(b"missing").hexdigest()),
		("DeviceAlreadyExistsError", hashlib.sha256(b"router-01").hexdigest()),
	]
	completed = [event for event in events if event["event"] == "request_completed"]
	assert [(event["method"], event["path"], event["status_code"]) for event in completed] == [
		("GET", "/health", 200), ("GET", "/no-such-route", 404),
		("GET", "/devices/{device_id}", 404),
		("POST", "/devices", 201), ("POST", "/devices", 409),
		("PATCH", "/devices/{device_id}/status", 200),
	]
	assert all(isinstance(event["duration_ms"], (int, float)) and event["duration_ms"] >= 0 for event in completed)
	assert "bad.secret" not in caplog.text
	assert "private-name" not in caplog.text
	assert "query-secret" not in caplog.text


def test_unhandled_error_response_includes_request_id(monkeypatch, caplog) -> None:
	app_logger = logging.getLogger("app")
	monkeypatch.setattr(app_logger, "handlers", [caplog.handler])
	monkeypatch.setattr(app_logger, "level", app_logger.level)
	monkeypatch.setattr(app_logger, "propagate", app_logger.propagate)
	configure_logging()
	monkeypatch.setattr(app.router, "routes", list(app.router.routes))

	@app.get("/test-request-id-error")
	async def failing_route():
		raise RuntimeError("database://user:password@host/secret")

	async def run_request():
		messages = []
		received = False

		async def receive():
			nonlocal received
			if not received:
				received = True
				return {"type": "http.request", "body": b"", "more_body": False}
			await asyncio.Event().wait()

		async def send(message):
			messages.append(message)

		scope = {
			"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
			"method": "GET", "scheme": "http", "path": "/test-request-id-error",
			"raw_path": b"/test-request-id-error", "query_string": b"", "root_path": "",
			"headers": [(b"x-request-id", b"error-1")],
			"client": ("127.0.0.1", 1234), "server": ("test", 80),
		}
		with pytest.raises(RuntimeError):
			await app(scope, receive, send)
		assert structlog.contextvars.get_contextvars() == {}
		return messages

	messages = asyncio.run(run_request())
	assert messages[0]["status"] == 500
	assert dict(messages[0]["headers"])[b"x-request-id"] == b"error-1"
	assert messages[1]["body"] == b"Internal Server Error"
	events = [json.loads(record.getMessage()) for record in caplog.records]
	assert [event["event"] for event in events] == ["request_failed", "request_completed"]
	error, completed = events
	assert error["level"] == "error"
	assert error["error_type"] == "RuntimeError"
	assert error["request_id"] == "error-1"
	assert any(frame["function"] == "failing_route" for frame in error["exception"])
	assert completed["request_id"] == "error-1"
	assert completed["status_code"] == 500
	assert completed["path"] == "/test-request-id-error"
	assert "password" not in caplog.text
	assert "database://" not in caplog.text