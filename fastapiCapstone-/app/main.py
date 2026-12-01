from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
import structlog

from app.db import models
from app.db.database import Base, engine
from app.logging_config import configure_logging, safe_device_id
from app.routes.alerts import router as alerts_router
from app.routes.devices import router as devices_router
from app.routes.health import router as health_router
from app.services.device_service import DeviceAlreadyExistsError, DeviceNotFoundError


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
	configure_logging()
	Base.metadata.create_all(bind=engine)
	yield


app = FastAPI(title="Device API", lifespan=lifespan)
logger = structlog.get_logger(__name__)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
	structlog.contextvars.clear_contextvars()
	started = time.perf_counter()
	status_code = 500
	try:
		incoming_id = request.headers.get("X-Request-ID")
		request_id = (
			incoming_id
			if incoming_id is not None and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", incoming_id)
			else uuid.uuid4().hex
		)
		request.state.request_id = request_id
		structlog.contextvars.bind_contextvars(request_id=request_id)
		response = await call_next(request)
		status_code = response.status_code
		response.headers["X-Request-ID"] = request_id
		return response
	except Exception as error:
		logger.exception("request_failed", error_type=type(error).__name__)
		raise
	finally:
		try:
			route = request.scope.get("route")
			logger.info(
				"request_completed",
				method=request.method,
				path=getattr(route, "path", request.url.path),
				status_code=status_code,
				duration_ms=(time.perf_counter() - started) * 1000,
			)
		finally:
			structlog.contextvars.clear_contextvars()


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, error: Exception) -> PlainTextResponse:
	response = PlainTextResponse("Internal Server Error", status_code=500)
	request_id = getattr(request.state, "request_id", None)
	if request_id is not None:
		response.headers["X-Request-ID"] = request_id
	return response


@app.exception_handler(DeviceAlreadyExistsError)
async def device_already_exists_handler(
	request: Request, error: DeviceAlreadyExistsError
) -> JSONResponse:
	logger.warning(
		"device_request_failed",
		error_type=type(error).__name__,
		device_id=safe_device_id(error.device_id) if error.device_id is not None else None,
	)
	return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(DeviceNotFoundError)
async def device_not_found_handler(
	request: Request, error: DeviceNotFoundError
) -> JSONResponse:
	logger.warning(
		"device_request_failed",
		error_type=type(error).__name__,
		device_id=safe_device_id(error.device_id) if error.device_id is not None else None,
	)
	return JSONResponse(status_code=404, content={"detail": str(error)})


app.include_router(devices_router)
app.include_router(alerts_router)
app.include_router(health_router)
