import hashlib
import logging
import sys

import structlog


SENSITIVE_FIELDS = frozenset({"password", "token", "api_key", "authorization", "secret"})


class SafeBoundLogger(structlog.stdlib.BoundLogger):
	def exception(self, event: str | None = None, *args: object, **kwargs: object) -> object:
		kwargs.setdefault("exc_info", True)
		return self._proxy_to_logger("error", event, *args, **kwargs)


def _safe_exception(
	_logger: object, _method_name: str, event_dict: dict[str, object]
) -> dict[str, object]:
	if event_dict.pop("exc_info", None):
		traceback = sys.exc_info()[2]
		frames = []
		while traceback is not None:
			code = traceback.tb_frame.f_code
			frames.append({"file": code.co_filename, "line": traceback.tb_lineno, "function": code.co_name})
			traceback = traceback.tb_next
		event_dict["exception"] = frames
	return event_dict


def _redact_sensitive_fields(
	_logger: object, _method_name: str, event_dict: dict[str, object]
) -> dict[str, object]:
	return {
		key: "***" if key.lower() in SENSITIVE_FIELDS else value
		for key, value in event_dict.items()
	}


def _safe_event_fields(
	_logger: object, _method_name: str, event_dict: dict[str, object]
) -> dict[str, object]:
	safe_fields = {
		"event", "device_id", "request_id", "method", "path", "status_code",
		"duration_ms", "error_type", "exception",
	}
	return {
		key: value for key, value in event_dict.items()
		if key in safe_fields or key.lower() in SENSITIVE_FIELDS
	}


def configure_logging() -> None:
	structlog.configure(
		processors=[
			structlog.contextvars.merge_contextvars,
			_safe_exception,
			_redact_sensitive_fields,
			_safe_event_fields,
			structlog.stdlib.add_log_level,
			structlog.processors.TimeStamper(fmt="iso", utc=True),
			structlog.processors.JSONRenderer(),
		],
		logger_factory=structlog.stdlib.LoggerFactory(),
		wrapper_class=SafeBoundLogger,
		cache_logger_on_first_use=False,
	)
	app_logger = logging.getLogger("app")
	app_logger.setLevel(logging.INFO)
	app_logger.propagate = False
	if not app_logger.handlers:
		app_logger.addHandler(logging.StreamHandler())


def safe_device_id(device_id: str) -> str:
	return hashlib.sha256(device_id.encode("utf-8", errors="surrogatepass")).hexdigest()