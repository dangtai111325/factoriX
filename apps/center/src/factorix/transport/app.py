"""FactoriX Center HTTP application.

Composition root (R2-E Phase B, B2). The routes, background loops and helpers that used to live here
moved, unchanged, to ``factorix.transport.http.deps``, ``factorix.transport.http.routers.*``,
``factorix.transport.ws.stream``, ``factorix.transport.background.*`` and ``factorix.transport.spa``.
This module creates the FastAPI app (lifespan, middleware, error handlers), includes the routers in
the original registration order and mounts the SPA. Every name that was importable from here still is
(re-exported through ``factorix.transport._app_compat``), and attribute patches on this module are forwarded
to the new modules (``factorix._shims``).
"""

from __future__ import annotations

import os

from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError

# Every name importable from this module before the split (original imports + moved code), see _app_compat.
from factorix.transport._app_compat import *  # noqa: F401,F403
from factorix.transport.http.routers import (
    probes as _probes_routes,
    auth as _auth_routes,
    installation as _installation_routes,
    integrations as _integration_routes,
    integrations_consent as _integration_consent_routes,
    integration_outputs as _integration_output_routes,
    integration_metrics as _integration_metrics_routes,
    system_health as _system_health_routes,
    alarms as _alarm_routes,
    reports as _report_routes,
    fleet as _fleet_routes,
    sync as _sync_routes,
    replication as _replication_routes,
    sites_resources as _sites_resources_routes,
    graph as _graph_routes,
    connections as _connections_routes,
    signals as _signals_routes,
    formulas_mappings as _formulas_mappings_routes,
    collector_status as _collector_status_routes,
    observations as _observations_routes,
    storage_legacy as _storage_legacy_routes,
    retention as _retention_routes,
    dashboards as _dashboards_routes,
    audit as _audit_routes,
    overview as _overview_routes,
    search as _search_routes,
    edge_legacy as _edge_legacy_routes,
    software_updates as _software_updates_routes,
)
from factorix.application.health.system import release_label
from factorix.transport.http.data_api_v1 import public_api
from factorix.transport.http.integration_metrics import IntegrationMetrics
from factorix.transport.ws import stream as _stream_routes


async def _join_cancelled(task: asyncio.Task[Any]) -> None:
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - shutdown must continue; the error is logged
        logger.exception("Background task %s failed during shutdown", task.get_name())


@asynccontextmanager
async def _background_generation(app: FastAPI, td_client: Any, is_leader: bool) -> AsyncIterator[None]:
    """Start one generation of the listener and, only under the lock, its writers."""
    stream_heartbeat_task = asyncio.create_task(hub.heartbeat_loop(lambda: iso_ms(utcnow())), name="stream-heartbeat")
    # HTTP and HTTPS have separate in-process hubs. Both need committed events,
    # but only the process holding the advisory lock may schedule writers.
    notify_task = asyncio.create_task(_pg_notify_bridge_loop(is_leader=is_leader), name="pg-notify-bridge")
    bg_tasks: list[asyncio.Task[Any]] = [stream_heartbeat_task, notify_task]
    from factorix.application.integration_metrics import run_metrics

    bg_tasks.append(asyncio.create_task(run_metrics(leader=is_leader), name="integration-metrics"))
    if is_leader:
        bg_tasks.append(asyncio.create_task(_background_health_loop(), name="health-loop"))
        from factorix.transport.background.health_loop import start_replication_workers

        from factorix.platform.after_commit import listen, unlisten
        from factorix.transport.background.live_worker import note_committed_ids

        async def note_models(events):
            for event in events:
                if event.get("kind") == "model_body" and event.get("group_id"):
                    note_committed_ids(event["tenant_id"], "model", [event["group_id"]])

        listen(note_models)
        bg_tasks.extend(start_replication_workers())
        from factorix.application.fleet.transfer import run_transfers
        bg_tasks.append(asyncio.create_task(run_transfers(),name="optional-peer-transfers"))
        from factorix.application.reports.worker import run_reports
        from factorix.application.alarms.worker import run_alarms

        bg_tasks.append(asyncio.create_task(run_reports(), name="reports"))
        bg_tasks.append(asyncio.create_task(run_alarms(), name="owner-alarms"))
        from factorix.application.integration_outputs.worker import run_outputs

        bg_tasks.append(asyncio.create_task(run_outputs(), name="integration-outputs"))
        # Data Model v2: one sampling scheduler, the only writer of model_state / model_snapshots.
        models_engine.ENGINE.start()
        # Managed recording of Data Model fields into user subtables (outbox -> TDengine), WS-H.
        from factorix.modules import storage_model_recorder

        if td_client is not None:
            storage_model_recorder.DISPATCHER.start(td_client)
    app.state.background_tasks = tuple(bg_tasks)
    app.state.is_background_leader = is_leader
    try:
        yield
    finally:
        app.state.is_background_leader = False
        # Signal every writer before waiting on any single shutdown path.
        for task in bg_tasks:
            task.cancel()
        cleanup = []
        if is_leader:
            unlisten(note_models)
            cleanup = [models_engine.ENGINE.stop(), storage_model_recorder.DISPATCHER.stop()]
        await asyncio.gather(*(_join_cancelled(task) for task in bg_tasks), *cleanup)
        app.state.background_tasks = ()


async def _supervise_background(app: FastAPI, td_client: Any, lock: Any, ready: asyncio.Event,
                                retry_s: float = 3.0) -> None:
    """Keep the local stream listener available while waiting for the writer lock."""
    try:
        while True:
            if not lock.acquired:
                async with _background_generation(app, td_client, False):
                    ready.set()
                    while not await lock.acquire():
                        await asyncio.sleep(retry_s)
            if not lock.acquired:
                continue
            async with _background_generation(app, td_client, True):
                ready.set()
                await lock.wait_lost()
                logger.warning("Background lock lost. Stopping writer generation before reacquisition.")
            await lock.release()
    finally:
        await lock.release()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from factorix.modules.history_repository import (
        TDengineHistoryRepository,
        TDengineModelSnapshotProvider,
        configure_history_provider,
        configure_model_snapshot_provider,
    )
    from factorix.platform.tdengine import TDEngineClient, TDEngineConfig

    from factorix.application.replication.ledger_batches import LedgerBatches
    from factorix.transport.background.leader import BackgroundLeaderLock

    cfg = _settings()
    td_client: TDEngineClient | None = None
    if cfg.tdengine_dsn:
        td_client = TDEngineClient(TDEngineConfig(dsn=cfg.tdengine_dsn, db_prefix=cfg.tdengine_db_prefix))
        live_provider = TDengineLiveStateProvider(td_client)
        history_provider = TDengineHistoryRepository(td_client)
        snapshot_provider = TDengineModelSnapshotProvider(td_client)
        configure_live_state_provider(live_provider)
        configure_history_provider(history_provider)
        configure_model_snapshot_provider(snapshot_provider)
        models_engine.ENGINE.live_provider = live_provider
        app.state.td_client = td_client
        app.state.live_state_provider = live_provider
        app.state.history_provider = history_provider
        app.state.model_snapshot_provider = snapshot_provider

    _wire_hub_freshness()
    app.state.is_background_leader = False
    worker = None
    app.state.ledger_batches = LedgerBatches()
    try:
        if not getattr(cfg, "run_background_workers", True):
            async with _background_generation(app, td_client, False):
                yield
        else:
            leader_lock = BackgroundLeaderLock(cfg.database_url)
            await leader_lock.acquire()
            ready = asyncio.Event()
            worker = asyncio.create_task(
                _supervise_background(app, td_client, leader_lock, ready), name="background-supervisor"
            )
            worker.add_done_callback(lambda _: ready.set())
            await ready.wait()
            if worker.done():
                await worker
                raise RuntimeError("Background scheduler stopped during startup")
            yield
    finally:
        await app.state.ledger_batches.close()
        if worker is not None:
            worker.cancel()
            await _join_cancelled(worker)
            await leader_lock.release()
        configure_live_state_provider(None)
        configure_history_provider(None)
        configure_model_snapshot_provider(None)
        models_engine.ENGINE.live_provider = None
        if td_client is not None:
            await td_client.close()


_CONSOLE_VERSION = "1.1.2"
app = FastAPI(
    title="FactoriX IIoT Center",
    version=release_label("FACTORIX_RELEASE_VERSION", os.getenv("FACTORIX_RELEASE_VERSION")) or _CONSOLE_VERSION,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)
app.add_middleware(IntegrationMetrics)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["content-type", "x-csrf-token", "x-bootstrap-token"],
)

# ``forgot`` (auth router) reads ``app.state.mailer``; hand it this app (B2 wiring, no behaviour change).
_auth_routes.app = app


@app.middleware("http")
async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
    integration = request.url.path.startswith(("/api/v1/integrations/", "/api/integration/"))
    supplied = None if integration else request.headers.get("x-correlation-id")
    request.state.correlation_id = supplied or uuid.uuid4().hex
    started = time.monotonic()
    response = await call_next(request)
    elapsed = time.monotonic() - started
    if elapsed > SLOW_REQUEST_S:
        # Responsiveness evidence (R3 P1): edge sync calls share this single event loop with the UI.
        path = getattr(request.scope.get("route"), "path", "<unmatched>")
        logger.warning("Slow request %s %s: %.2f s (status %s)", request.method, path, elapsed, response.status_code)
    if integration:
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Correlation-Id"] = request.state.correlation_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    # img-src data: — Dashboard image widgets embed their (validated PNG/JPEG/WebP/GIF) image as a data URL
    # and the grid's resize handle is an inline SVG; without it the browser blocks every such image.
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "font-src 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    return response


@app.exception_handler(RequestValidationError)
async def request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Pydantic validation details can include the entire submitted credential object.
    if request.url.path.startswith(("/api/v1/integrations/", "/api/v1/system/diagnostics")):
        return json_error(
            422, "INVALID_REQUEST", "Invalid integration request.",
            correlation_id=correlation_id(request),
        )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(AppError)
async def app_error(request: Request, exc: AppError) -> JSONResponse:
    headers = {}
    if exc.extra.get("retry_after_seconds"):
        headers["Retry-After"] = str(exc.extra["retry_after_seconds"])
    return json_error(
        exc.status,
        exc.code,
        exc.message,
        correlation_id=correlation_id(request),
        field_errors=exc.field_errors,
        retryable=exc.retryable,
        headers=headers,
        extra={key: value for key, value in exc.extra.items() if key != "secret"},
    )


@app.exception_handler(StorageObjectError)
async def storage_object_error(request: Request, exc: StorageObjectError) -> JSONResponse:
    """Storage validation / saga errors are client-visible errors with a code, never a bare 500 (R1-04)."""
    return json_error(
        int(getattr(exc, "http_status", 422)),
        exc.code or "STORAGE_OPERATION_FAILED",
        str(exc),
        correlation_id=correlation_id(request),
        field_errors=getattr(exc, "field_errors", None) or [],
        retryable=exc.code in ("STORAGE_ENGINE_UNAVAILABLE", "PUBLISH_FAILED"),
    )


def _mount_spa() -> None:
    cfg = _settings()
    if not cfg.web_dist:
        return
    root = Path(cfg.web_dist).resolve()
    index = root / "index.html"
    if not index.is_file():
        return

    assets_dir = (root / "assets").resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str, request: Request) -> Response:
        candidate = (root / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(root):
            if candidate.name == "index.html" or candidate.suffix in {".html", ".htm"}:
                return FileResponse(candidate, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
            # R1-25: Vite assets carry a content hash in their name, so they never change: cache them
            # for a year and send text assets gzip-compressed (the main bundle is ~2.8 MB raw).
            headers: dict[str, str] = {}
            if candidate.is_relative_to(assets_dir):
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            if candidate.suffix in _GZIP_SUFFIXES and "gzip" in request.headers.get("accept-encoding", "").lower():
                body = _gzipped(str(candidate), candidate.stat().st_mtime_ns)
                if body is not None:
                    media_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
                    if media_type.startswith("text/") or media_type.endswith("javascript"):
                        media_type += "; charset=utf-8"
                    headers.update({"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
                    return Response(content=body, media_type=media_type, headers=headers)
            # Minimal appliance images may lack the system MIME database for WOFF2.
            media_type = "font/woff2" if candidate.suffix.lower() == ".woff2" else None
            return FileResponse(candidate, headers=headers or None, media_type=media_type)
        return FileResponse(index, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


# Route tables replayed onto the app in the original registration order (B2; routes stay on app.router).
_probes_routes.router.register(app)
_auth_routes.router.register(app)
_installation_routes.router.register(app)
_integration_routes.router.register(app)
_integration_consent_routes.router.register(app)
_integration_output_routes.router.register(app)
_integration_metrics_routes.router.register(app)
_system_health_routes.router.register(app)
_alarm_routes.router.register(app)
_report_routes.router.register(app)
app.mount("/api/integration/v1", public_api, name="integration_v1")
_fleet_routes.router.register(app)
_sync_routes.router.register(app)
_replication_routes.router.register(app)
_sites_resources_routes.router.register(app)
_graph_routes.router.register(app)
_connections_routes.router.register(app)
_signals_routes.router.register(app)
_formulas_mappings_routes.router.register(app)
_collector_status_routes.router.register(app)
_observations_routes.router.register(app)
_storage_legacy_routes.router.register(app)
_retention_routes.router.register(app)
_dashboards_routes.router.register(app)
_audit_routes.router.register(app)
_overview_routes.router.register(app)
_search_routes.router.register(app)
_edge_legacy_routes.router.register(app)
_software_updates_routes.router.register(app)
_stream_routes.router.register(app)

from factorix.application.replication.live_cutover import authorize_transport
from factorix.transport.ws.replication_live import serve_replication_live
from fastapi import WebSocket


@app.websocket("/api/v1/replication/live")
async def replication_live_socket(socket: WebSocket):
    await serve_replication_live(socket, authorize_transport)

app.include_router(data_models_api.build_router(admin, db_session))
app.include_router(storage_api.build_router(admin, db_session))
app.include_router(telemetry_reset.build_router(admin, db_session))
_mount_spa()


from factorix import _shims  # noqa: E402

_shims.forward_patches(
    __name__,
    "factorix.transport.http.deps",
    "factorix.transport.ws.stream",
    "factorix.transport.background.notify_bridge",
    "factorix.transport.background.health_loop",
    "factorix.transport.http.routers.probes",
    "factorix.transport.http.routers.auth",
    "factorix.transport.http.routers.installation",
    "factorix.transport.http.routers.fleet",
    "factorix.transport.http.routers.sync",
    "factorix.transport.http.routers.replication",
    "factorix.transport.http.routers.sites_resources",
    "factorix.transport.http.routers.graph",
    "factorix.transport.http.routers.connections",
    "factorix.transport.http.routers.signals",
    "factorix.transport.http.routers.formulas_mappings",
    "factorix.transport.http.routers.collector_status",
    "factorix.transport.http.routers.observations",
    "factorix.transport.http.routers.storage_legacy",
    "factorix.transport.http.routers.retention",
    "factorix.transport.http.routers.dashboards",
    "factorix.transport.http.routers.audit",
    "factorix.transport.http.routers.overview",
    "factorix.transport.http.routers.search",
    "factorix.transport.http.routers.edge_legacy",
    "factorix.transport.spa",
)
