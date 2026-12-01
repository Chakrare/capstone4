# Device API

A small modular FastAPI service for registering and managing network devices. Routes handle HTTP requests, the service layer applies device rules, the SQLAlchemy repository stores records in SQLite, and the events module creates alerts when a device goes offline.

Device and alert data is stored in the local `netpulse.db` SQLite database and persists across application restarts.

## Logging

Application logs default to INFO and emit one JSON object per event. For example:

```json
{"event":"request_completed","level":"info","timestamp":"2026-12-01T06:59:43Z","request_id":"lab-trace-401","method":"PATCH","path":"/devices/{device_id}/status","status_code":200,"duration_ms":30.65}
```

`request_id` identifies a single HTTP request and correlates its events. HTTP responses include the same `X-Request-ID`; incoming IDs must be 1-64 ASCII letters, numbers, underscores, or hyphens, otherwise a new ID is generated. `device_id` identifies a device across requests and is logged as a SHA-256 fingerprint, not the raw ID. Fingerprints are deterministic and should not be treated as secret if device IDs are predictable.

INFO events record registration requests, successful registrations, status changes, offline alert creation, and request completion. Repeating the current status does not produce a status-change event. WARNING events record handled device-not-found and duplicate-device errors. ERROR events record unexpected exceptions with their type and stack frame locations, without exception messages.

Application events exclude query strings and request bodies. Top-level fields named `password`, `token`, `api_key`, `authorization`, or `secret` are redacted case-insensitively. Redaction is a last-resort safety net: developers must still avoid logging whole bodies, personal data, nested sensitive structures, credentials, connection URLs, and raw exception messages. Uvicorn's separate access logs can include raw paths and query strings, so never put secrets in URLs.

## Setup

From the project root, create and activate a virtual environment, then install the dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run

Start the development server from the project root:

```bash
python -m uvicorn app.main:app --reload
```

Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) for the interactive Swagger UI. The generated OpenAPI document is at [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json).

## Runtime model

Uvicorn is the ASGI server, and FastAPI is the ASGI application it runs. ASGI supports asynchronous endpoints such as the simulated device probe. The application uses synchronous SQLAlchemy sessions; in particular, the probe performs a synchronous lookup inside its async handler, which briefly blocks the event loop. This is a small-lab trade-off, not a production pattern. A production service should use an async database driver or offload synchronous database work. The older WSGI interface is synchronous and does not provide ASGI's native async endpoint model.

Run the standalone asynchronous probe timing demo from the project root (no database or API server required):

```bash
python -m examples.async_probe_demo
```

## Endpoints

- `POST /devices` registers a device and returns `201`.
- `GET /devices` lists registered devices.
- `GET /devices/summary` returns device totals, status counts, and sorted unique device types.
- `GET /devices/{device_id}` retrieves a device.
- `PATCH /devices/{device_id}/status` updates a device to `online` or `offline`.
- `GET /alerts` lists offline alerts. An alert is created when an existing device changes from `online` to `offline`.
- `GET /health` returns `{"status":"ok"}`.

Device types are `router`, `switch`, or `server`; IP addresses must be IPv4. Status defaults to `online` when omitted during registration.

## Tests

Run the service tests from the project root:

```bash
python -m pytest -q
```
