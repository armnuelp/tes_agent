"""Local-only FastAPI vehicle telemetry service."""
import argparse
import asyncio
import json
import re
import sqlite3
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .store import Store

ROOT = Path(__file__).resolve().parent.parent
DEVICE_IDS = ("VEH-001", "VEH-002", "VEH-003")
DEVICE_PATTERN = re.compile(r"^VEH-00[1-3]$")
MAX_BODY_BYTES = 4096
OFFLINE_SECONDS = 5.0


class Telemetry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    device_id: str = Field(pattern=r"^VEH-00[1-3]$")
    timestamp: datetime
    voltage: float = Field(ge=0, le=1000, allow_inf_nan=False)
    current: float = Field(ge=0, le=1000, allow_inf_nan=False)
    rpm: float = Field(ge=0, le=30000, allow_inf_nan=False)
    temperature: float = Field(ge=-50, le=250, allow_inf_nan=False)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)

    @field_validator("timestamp", mode="before")
    @classmethod
    def parse_timestamp(cls, value):
        if not isinstance(value, str):
            raise ValueError("timestamp must be an ISO-8601 string")
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid ISO-8601 timestamp") from exc

    @field_validator("timestamp")
    @classmethod
    def aware_timestamp(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        try:
            return value.astimezone(timezone.utc)
        except OverflowError as exc:
            raise ValueError("timestamp outside UTC range") from exc

    def canonical(self):
        result = self.model_dump()
        result["timestamp"] = self.timestamp.isoformat(timespec="microseconds")
        return result


class Hub:
    """One bounded latest-state queue per client prevents memory growth."""
    def __init__(self, max_clients=16):
        self.queues, self.max_clients = set(), max_clients

    async def connect(self, websocket):
        if len(self.queues) >= self.max_clients:
            await websocket.close(code=1013, reason="Connection capacity reached")
            return None
        queue = asyncio.Queue(maxsize=1)
        self.queues.add(queue)  # Reserve before await, so simultaneous accepts cannot oversubscribe.
        try:
            await websocket.accept()
        except BaseException:
            self.queues.discard(queue)
            raise
        return queue

    def disconnect(self, queue):
        self.queues.discard(queue)

    def publish(self, event):
        payload = json.dumps(event, separators=(",", ":"), allow_nan=False)
        for queue in tuple(self.queues):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                # A None marker triggers a complete resync for a slow client.
                queue.put_nowait(None)
            else:
                queue.put_nowait(payload)


def create_app(db_path=None, clock=None, retention=20000):
    if clock is None:
        class Clock:
            now = staticmethod(lambda: datetime.now(timezone.utc))
            monotonic = staticmethod(time.monotonic)
        clock = Clock()
    path = Path(db_path or ROOT / "data" / "telemetry.sqlite3")

    seen, hub = {}, Hub()

    def same_origin(headers):
        origin, host = headers.get("origin"), headers.get("host")
        return origin is None or origin in (f"http://{host}", f"https://{host}")

    def device_states():
        now, devices = clock.monotonic(), []
        for device in DEVICE_IDS:
            latest = app.state.store.latest(device)
            last = seen.get(device)
            devices.append(dict(device_id=device,
                                online=last is not None and now-last < OFFLINE_SECONDS,
                                latest=latest,
                                total_energy_wh=latest["energy_wh"] if latest else 0.0))
        return devices

    def snapshot():
        return dict(type="snapshot", devices=device_states(),
                    history={d: app.state.store.history(d, 60) for d in DEVICE_IDS},
                    alerts={d: app.state.store.alerts(d, 40) for d in DEVICE_IDS})

    async def offline_watcher():
        # Consume each deadline once. A subsequent valid sample re-arms it.
        while True:
            await asyncio.sleep(.25)
            now = clock.monotonic()
            expired = [d for d, tick in seen.items() if now-tick >= OFFLINE_SECONDS]
            if expired:
                for d in expired:
                    del seen[d]
                if hub.queues:
                    hub.publish(dict(type="status", devices=device_states()))

    @asynccontextmanager
    async def lifespan(app):
        path.parent.mkdir(parents=True, exist_ok=True)
        seen.clear()
        app.state.store = Store(path, clock, retention)
        task = asyncio.create_task(offline_watcher())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            app.state.store.close()

    app = FastAPI(title="Vehicle Telemetry", version="1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def security(request: Request, call_next):
        if not same_origin(request.headers):
            return JSONResponse({"detail": "Cross-origin requests disabled"}, status_code=403)
        if request.url.path == "/api/telemetry":
            if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
                return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
            try:
                length = int(request.headers.get("content-length", "0"))
            except ValueError:
                return JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)
            if length > MAX_BODY_BYTES:
                return JSONResponse({"detail": "Request body too large"}, status_code=413)

        response = await call_next(request)
        response.headers.update({
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
                "connect-src 'self' ws: wss:; img-src 'self' data:; object-src 'none'; "
                "base-uri 'none'; frame-ancestors 'none'"})
        return response

    @app.exception_handler(sqlite3.OperationalError)
    async def database_unavailable(_request, _exc):
        return JSONResponse({"detail": "Storage temporarily unavailable"}, status_code=503,
                            headers={"Retry-After": "1"})

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _exc):
        return JSONResponse({"detail": "Invalid telemetry payload"}, status_code=422)

    def known(device):
        if not DEVICE_PATTERN.fullmatch(device):
            raise HTTPException(404, "Device not found")
        return device

    @app.get("/")
    async def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.post("/api/telemetry", status_code=201)
    async def ingest(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(chunk) + len(body) > MAX_BODY_BYTES:
                raise HTTPException(413, 'Request body too large')
            body.extend(chunk)
        try:
            data = Telemetry.model_validate_json(bytes(body))
        except ValidationError:
            raise HTTPException(422, 'Invalid telemetry payload') from None
        now = clock.now()
        if data.timestamp > now+timedelta(seconds=5) or data.timestamp < now-timedelta(seconds=30):
            raise HTTPException(422, "Timestamp outside ingestion window")
        last = seen.get(data.device_id)
        tick = clock.monotonic()
        result = request.app.state.store.ingest(data.canonical(),
                    continuous=last is not None and tick-last < OFFLINE_SECONDS)
        if result["status"] == "duplicate":
            return JSONResponse(result, status_code=200)
        if result["status"] == "out_of_order":
            raise HTTPException(409, "Out-of-order telemetry rejected")
        seen[data.device_id] = tick
        if hub.queues:
            hub.publish(dict(type="telemetry", telemetry=result["telemetry"],
                             alerts=result["alerts"], devices=device_states()))
        return result

    @app.get("/api/devices")
    async def devices():
        return device_states()

    @app.get("/api/devices/{device}/history")
    async def history(device: str, limit: Annotated[int, Field(ge=1, le=500)] = 120):
        return app.state.store.history(known(device), limit)

    @app.get("/api/devices/{device}/alerts")
    async def alerts(device: str, limit: Annotated[int, Field(ge=1, le=100)] = 100):
        return app.state.store.alerts(known(device), limit)

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        if not same_origin(ws.headers):
            await ws.close(code=1008)
            return
        queue = await hub.connect(ws)
        if queue is None:
            return

        async def send():
            await ws.send_json(snapshot())
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=3)
                except TimeoutError:
                    payload = json.dumps(dict(type='status', devices=device_states()))
                if payload is None:
                    payload = json.dumps(snapshot())
                await asyncio.wait_for(ws.send_text(payload), timeout=3)

        sender = asyncio.create_task(send())
        receiver = asyncio.create_task(ws.receive())
        tasks = (sender, receiver)
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done and receiver.result()['type'] == 'websocket.receive':
                await ws.close(code=1008, reason='Read-only stream')
            if sender in done:
                sender.result()
        except TimeoutError:
            with suppress(WebSocketDisconnect, OSError, TimeoutError):
                await asyncio.wait_for(ws.close(code=1013), timeout=1)
        except (WebSocketDisconnect, OSError, asyncio.CancelledError):
            pass
        finally:
            hub.disconnect(queue)
            for task in tasks:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser(description="Local-only vehicle telemetry monitor")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "telemetry.sqlite3")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(create_app(args.db), host="127.0.0.1", port=args.port, workers=1, access_log=False,
                ws="websockets-sansio", ws_max_size=4096, limit_concurrency=64, proxy_headers=False)
