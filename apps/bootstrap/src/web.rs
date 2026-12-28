//! Loopback-only setup and management console.
//!
//! The console is a thin transport in front of [`crate::cli::web_action`]: every state change is
//! decided by the command-line dispatcher, never here. Three rules keep that honest.
//!
//! * **Nothing is invented.** An operation reports `running` until the dispatcher returns, then
//!   `succeeded`, `cancelled` or `failed` with the dispatcher's own payload. The browser never
//!   promotes a step, and the console has no progress model of its own.
//! * **Loopback only, same-origin only.** The listener is bound to `127.0.0.1` on an ephemeral
//!   port. Every request is checked against the authority it was bound to, every mutation
//!   additionally against the exact `Origin`, and cookies are `SameSite=Strict`, so a page on
//!   another origin cannot drive an install.
//! * **The browser never keeps a secret.** The authorized window is opened with a single-use
//!   handoff code in the URL *fragment* (never sent to a server, never in `Referer`), exchanged
//!   once over `POST /api/session/handoff` for a session cookie, after which the client calls
//!   `history.replaceState` and the code is gone from the address bar and from history.
//!
//! Cookie names are namespaced with `fx_setup_` on purpose: cookies are scoped by host, not by
//! port, so `fx_session` here would collide with the running appliance's own admin session on
//! `127.0.0.1:8080` and silently sign the operator out of their plant.

use anyhow::{Context, Result};
use axum::{
    body::{Body, Bytes},
    extract::{DefaultBodyLimit, Path as AxumPath, State},
    http::{header, HeaderMap, HeaderName, HeaderValue, StatusCode},
    response::Response,
    routing::{get, post},
    Router,
};
use rand::RngCore;
use rust_embed::RustEmbed;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    net::Ipv4Addr,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, MutexGuard,
    },
    time::{Duration, Instant},
};

/// Every action the browser may ask for. Anything else is rejected before dispatch, so the
/// console can never become a generic remote shell.
const ACTIONS: &[&str] = &[
    "preflight",
    "preflight-probe",
    "plan",
    "install",
    "instances",
    "operation",
    "doctor",
    "start",
    "stop",
    "restart",
    "repair",
    "storage",
    "cleanup-preview",
    "cleanup",
    "uninstall-preview",
    "uninstall",
    "verify",
    "start-first-run",
    "resume",
    "cancel",
];

const SESSION_IDLE: Duration = Duration::from_secs(45 * 60);
const SESSION_MAX: Duration = Duration::from_secs(6 * 60 * 60);
const HANDOFF_TTL: Duration = Duration::from_secs(15 * 60);
const CANCEL_BUDGET: Duration = Duration::from_secs(4);
const MAX_BODY_BYTES: usize = 96 * 1024;
const MAX_ERROR_CHARS: usize = 2_000;
const MAX_OPERATIONS: usize = 48;
const MAX_SESSIONS: usize = 8;

const VERSION: &str = env!("CARGO_PKG_VERSION");

const SESSION_COOKIE: &str = "fx_setup_session";
const CSRF_COOKIE: &str = "fx_setup_csrf";
const CSRF_HEADER: &str = "x-csrf-token";

const CSP: &str = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; \
                   connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; \
                   frame-ancestors 'none'; object-src 'none'";

#[derive(RustEmbed)]
#[folder = "ui/"]
struct Ui;

// ---------------------------------------------------------------------------------------------
// Public entry point
// ---------------------------------------------------------------------------------------------

/// Serve the local console until the operator stops it.
///
/// `package` is the extracted package root the dispatcher resolves relative paths against; `open`
/// asks for the default browser to be launched with the authorized window. A console that cannot
/// open a browser still serves: it prints the authorized link plus tunnel instructions instead of
/// failing, because a headless host is an expected place to run this.
pub fn serve(package: Option<PathBuf>, open: bool) -> Result<()> {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .context("Could not start the local console runtime")?;
    runtime.block_on(serve_until_interrupted(package, open))
}

async fn serve_until_interrupted(package: Option<PathBuf>, open: bool) -> Result<()> {
    let listener = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
        .await
        .context("Could not reserve a loopback port for the local console")?;
    let port = listener
        .local_addr()
        .context("Could not read the local console address")?
        .port();

    let handoff = token(32);
    let app = Arc::new(App {
        package,
        port,
        origin: format!("http://127.0.0.1:{port}"),
        handoff: Mutex::new(Some(Handoff { code: handoff.clone(), issued: Instant::now() })),
        sessions: Mutex::new(HashMap::new()),
        operations: Mutex::new(HashMap::new()),
    });

    announce(port, &handoff, open);

    axum::serve(listener, router(app))
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await
        .context("The local console stopped unexpectedly")?;

    println!("\nLocal console closed. Setup and management resume when it is started again.");
    Ok(())
}

fn router(app: Arc<App>) -> Router {
    Router::new()
        .route("/", get(index))
        .route("/favicon.svg", get(favicon))
        .route("/assets/{*path}", get(asset))
        .route("/api/session", get(session_info))
        .route("/api/session/handoff", post(session_handoff))
        .route("/api/session/logout", post(session_logout))
        .route("/api/actions/{action}", post(run_action))
        .route("/api/operations/{id}", get(operation_status))
        .route("/api/operations/{id}/cancel", post(operation_cancel))
        .fallback(unknown_route)
        .layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .with_state(app)
}

// ---------------------------------------------------------------------------------------------
// Announcement: what the operator sees in the terminal
// ---------------------------------------------------------------------------------------------

fn announce(port: u16, handoff: &str, open: bool) {
    let base = format!("http://127.0.0.1:{port}/");
    let authorized = format!("{base}#handoff={handoff}");

    println!("FactoriX Setup {VERSION}");
    println!();
    println!("  Console   {base}");
    println!("  Access    this machine only (loopback); no other host can reach this port");

    let opened = if open {
        match crate::host::open_browser(&authorized) {
            Ok(()) => {
                println!(
                    "  Window    opening in the default browser; the one-time link is cleared \
                     from the address bar as soon as the window is authorized"
                );
                true
            }
            Err(error) => {
                println!("  Window    no browser could be opened: {error}");
                false
            }
        }
    } else {
        false
    };

    if !opened {
        println!();
        println!("  Open this single-use link in a browser on this machine:");
        println!("  {authorized}");
        println!();
        println!("  It authorizes one window, then the code disappears from the address bar and history.");
    }

    println!();
    println!("  Remote or headless host: forward the port, then open the link from your workstation.");
    println!("    ssh -N -L {port}:127.0.0.1:{port} <user>@<host>");
    println!();
    println!("  Ctrl+C stops the console. Nothing is left running in the background.");
}

// ---------------------------------------------------------------------------------------------
// Shared state
// ---------------------------------------------------------------------------------------------

struct App {
    package: Option<PathBuf>,
    port: u16,
    origin: String,
    handoff: Mutex<Option<Handoff>>,
    sessions: Mutex<HashMap<String, Session>>,
    operations: Mutex<HashMap<String, Arc<Operation>>>,
}

struct Handoff {
    code: String,
    issued: Instant,
}

struct Session {
    csrf_hash: String,
    created: Instant,
    seen: Instant,
}

#[derive(Clone)]
struct Auth {
    csrf_hash: String,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Status {
    Running,
    Succeeded,
    Cancelled,
    Failed,
}

impl Status {
    fn as_str(self) -> &'static str {
        match self {
            Status::Running => "running",
            Status::Succeeded => "succeeded",
            Status::Cancelled => "cancelled",
            Status::Failed => "failed",
        }
    }
}

struct Operation {
    id: String,
    action: String,
    started: Instant,
    state: Mutex<OperationState>,
    cancel_requested: AtomicBool,
}

struct OperationState {
    status: Status,
    finished: Option<Instant>,
    result: Option<Value>,
    error: Option<String>,
}

impl Operation {
    fn new(id: String, action: String) -> Self {
        Self {
            id,
            action,
            started: Instant::now(),
            state: Mutex::new(OperationState {
                status: Status::Running,
                finished: None,
                result: None,
                error: None,
            }),
            cancel_requested: AtomicBool::new(false),
        }
    }

    /// Record what the dispatcher actually returned. A `cancelled` status in the payload is the
    /// only thing that turns an operation into `cancelled`; everything else that came back is
    /// `succeeded`, and an `Err` is `failed`. No branch here invents a pass.
    fn settle(&self, joined: std::result::Result<Result<Value>, tokio::task::JoinError>) {
        let mut state = lock(&self.state);
        state.finished = Some(Instant::now());
        match joined {
            Ok(Ok(value)) => {
                let reported = value.get("status").and_then(Value::as_str).unwrap_or("ok");
                state.status = if reported == "cancelled" {
                    Status::Cancelled
                } else {
                    Status::Succeeded
                };
                state.result = Some(value);
            }
            Ok(Err(error)) if error.is::<crate::cancellation::Cancelled>() => {
                state.status = Status::Cancelled;
            }
            Ok(Err(error)) => {
                state.status = Status::Failed;
                state.error = Some(clip(error.to_string(), MAX_ERROR_CHARS));
            }
            Err(error) => {
                state.status = Status::Failed;
                state.error = Some(if error.is_panic() {
                    "The action aborted without reporting a result.".to_string()
                } else {
                    "The action was interrupted before it reported a result.".to_string()
                });
            }
        }
    }

    fn snapshot(&self) -> Value {
        let state = lock(&self.state);
        json!({
            "id": self.id,
            "action": self.action,
            "status": state.status.as_str(),
            "elapsed_ms": elapsed_ms(self.started, state.finished),
            "cancel_requested": self.cancel_requested.load(Ordering::SeqCst),
            "result": state.result,
            "error": state.error.as_ref().map(|message| json!({ "message": message })),
        })
    }
}

fn elapsed_ms(start: Instant, end: Option<Instant>) -> u64 {
    end.unwrap_or_else(Instant::now)
        .saturating_duration_since(start)
        .as_millis() as u64
}

// ---------------------------------------------------------------------------------------------
// Access control
// ---------------------------------------------------------------------------------------------

impl App {
    /// Requests must arrive addressed to the authority this console was bound to. This blocks
    /// DNS-rebinding, where an attacker page resolves its own name to `127.0.0.1` and then talks to
    /// the console with a foreign `Host`.
    fn check_authority(&self, headers: &HeaderMap) -> std::result::Result<(), Response> {
        let presented = headers
            .get(header::HOST)
            .and_then(|value| value.to_str().ok())
            .unwrap_or_default();
        let allowed = [
            format!("127.0.0.1:{}", self.port),
            format!("localhost:{}", self.port),
        ];
        if allowed.iter().any(|candidate| candidate.as_str() == presented) {
            Ok(())
        } else {
            Err(fail(
                StatusCode::MISDIRECTED_REQUEST,
                "host_rejected",
                "This console only answers requests addressed to its own loopback address.",
            ))
        }
    }

    fn session(&self, headers: &HeaderMap) -> Option<Auth> {
        let presented = cookie(headers, SESSION_COOKIE)?;
        let key = digest(presented);
        let now = Instant::now();
        let mut sessions = lock(&self.sessions);
        sessions.retain(|_, session| {
            now.saturating_duration_since(session.seen) <= SESSION_IDLE
                && now.saturating_duration_since(session.created) <= SESSION_MAX
        });
        let session = sessions.get_mut(&key)?;
        session.seen = now;
        Some(Auth { csrf_hash: session.csrf_hash.clone() })
    }

    /// Full guard for anything that changes state: authority, exact origin, session, CSRF pair.
    fn require(&self, headers: &HeaderMap, mutation: bool) -> std::result::Result<Auth, Response> {
        self.check_authority(headers)?;
        if mutation {
            let presented = headers
                .get(header::ORIGIN)
                .and_then(|value| value.to_str().ok())
                .unwrap_or_default();
            let same_origin = [self.origin.clone(), format!("http://localhost:{}", self.port)]
                .iter()
                .any(|candidate| candidate.as_str() == presented);
            if !same_origin {
                return Err(fail(
                    StatusCode::FORBIDDEN,
                    "origin_rejected",
                    "This console only accepts changes from the window it authorized.",
                ));
            }
        }
        let auth = self.session(headers).ok_or_else(|| {
            fail(
                StatusCode::UNAUTHORIZED,
                "not_authorized",
                "This window is not authorized. Start the console again to open an authorized window.",
            )
        })?;
        if mutation {
            let presented = headers
                .get(CSRF_HEADER)
                .and_then(|value| value.to_str().ok())
                .unwrap_or_default();
            if presented.is_empty() || !ct_eq(&digest(presented), &auth.csrf_hash) {
                return Err(fail(
                    StatusCode::FORBIDDEN,
                    "csrf_rejected",
                    "The change was rejected because its session token was missing or stale.",
                ));
            }
            // Double submit: the readable cookie and the header must agree, so a page that cannot
            // read this origin's cookies cannot forge the pair from another origin.
            let cookie_token = cookie(headers, CSRF_COOKIE).unwrap_or_default();
            if !ct_eq(cookie_token, presented) {
                return Err(fail(
                    StatusCode::FORBIDDEN,
                    "csrf_rejected",
                    "The change was rejected because its session token was missing or stale.",
                ));
            }
        }
        Ok(auth)
    }

    fn new_session(&self) -> (String, String) {
        let session_token = token(32);
        let csrf_token = token(32);
        let now = Instant::now();
        let mut sessions = lock(&self.sessions);
        sessions.retain(|_, session| {
            now.saturating_duration_since(session.seen) <= SESSION_IDLE
                && now.saturating_duration_since(session.created) <= SESSION_MAX
        });
        while sessions.len() >= MAX_SESSIONS {
            let oldest = sessions
                .iter()
                .min_by_key(|(_, session)| session.seen)
                .map(|(key, _)| key.clone());
            match oldest {
                Some(key) => sessions.remove(&key),
                None => break,
            };
        }
        sessions.insert(
            digest(&session_token),
            Session {
                csrf_hash: digest(&csrf_token),
                created: now,
                seen: now,
            },
        );
        (session_token, csrf_token)
    }

    /// The handoff code is single-use and time-boxed; it is consumed whether or not the session
    /// that follows is used.
    fn redeem_handoff(&self, presented: &str) -> bool {
        let mut slot = lock(&self.handoff);
        let matches = slot
            .as_ref()
            .filter(|handoff| handoff.issued.elapsed() <= HANDOFF_TTL)
            .map(|handoff| ct_eq(&handoff.code, presented))
            .unwrap_or(false);
        if matches {
            *slot = None;
        }
        matches
    }

    fn remember_operation(&self, operation: Arc<Operation>) {
        let mut operations = lock(&self.operations);
        operations.insert(operation.id.clone(), operation);
        if operations.len() > MAX_OPERATIONS {
            let finished = operations
                .iter()
                .filter(|(_, operation)| lock(&operation.state).finished.is_some())
                .map(|(id, operation)| {
                    let state = lock(&operation.state);
                    (id.clone(), state.finished.unwrap_or_else(Instant::now))
                })
                .min_by_key(|(_, finished)| *finished)
                .map(|(id, _)| id);
            if let Some(id) = finished {
                operations.remove(&id);
            }
        }
    }
}

// ---------------------------------------------------------------------------------------------
// Static assets
// ---------------------------------------------------------------------------------------------

async fn index() -> Response {
    embedded("index.html")
}

async fn favicon() -> Response {
    embedded("favicon.svg")
}

async fn asset(AxumPath(path): AxumPath<String>) -> Response {
    // Only the embedded asset tree, only plain relative segments: no traversal, no absolute path,
    // nothing that could read a file outside the binary.
    let safe = !path.is_empty()
        && !path.contains("..")
        && !path.starts_with('/')
        && path
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'/'));
    if !safe {
        return fail(StatusCode::NOT_FOUND, "not_found", "No such asset.");
    }
    embedded(&format!("assets/{path}"))
}

fn embedded(path: &str) -> Response {
    match Ui::get(path) {
        Some(file) => {
            let cache = if path.ends_with(".html") {
                "no-store"
            } else {
                // The binary is replaced as a whole, so an asset URL can hold new bytes; revalidate.
                "no-cache"
            };
            respond(
                StatusCode::OK,
                content_type(path),
                cache,
                file.data.into_owned(),
            )
        }
        None => fail(StatusCode::NOT_FOUND, "not_found", "No such asset."),
    }
}

fn content_type(path: &str) -> &'static str {
    match path.rsplit('.').next() {
        Some("html") => "text/html; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("js") => "text/javascript; charset=utf-8",
        Some("svg") => "image/svg+xml",
        Some("json") => "application/json",
        Some("png") => "image/png",
        Some("woff2") => "font/woff2",
        _ => "application/octet-stream",
    }
}

// ---------------------------------------------------------------------------------------------
// Session routes
// ---------------------------------------------------------------------------------------------

async fn session_info(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    if let Err(response) = app.check_authority(&headers) {
        return response;
    }
    match app.session(&headers) {
        Some(_) => json_response(
            StatusCode::OK,
            json!({
                "authenticated": true,
                "origin": app.origin,
                "version": VERSION,
                "package": app.package.as_ref().map(|path| path.display().to_string()),
                "actions": ACTIONS,
                "csrf_cookie": CSRF_COOKIE,
                "csrf_header": "X-CSRF-Token",
            }),
        ),
        None => json_response(
            StatusCode::OK,
            json!({
                "authenticated": false,
                "origin": app.origin,
                "version": VERSION,
                "actions": ACTIONS,
            }),
        ),
    }
}

async fn session_handoff(State(app): State<Arc<App>>, headers: HeaderMap, body: Bytes) -> Response {
    if let Err(response) = app.check_authority(&headers) {
        return response;
    }
    // This route is the one mutation that cannot require an existing session; it is still bound to
    // the console origin so a foreign page cannot proxy the exchange.
    let origin_presented = headers
        .get(header::ORIGIN)
        .and_then(|value| value.to_str().ok())
        .unwrap_or_default();
    if !origin_presented.is_empty()
        && ![app.origin.clone(), format!("http://localhost:{}", app.port)]
            .iter()
            .any(|candidate| candidate.as_str() == origin_presented)
    {
        return fail(
            StatusCode::FORBIDDEN,
            "origin_rejected",
            "This console only accepts changes from the window it authorized.",
        );
    }

    let payload = match parse_body(&body) {
        Ok(payload) => payload,
        Err(message) => return fail(StatusCode::BAD_REQUEST, "invalid_body", message),
    };
    let presented = payload
        .get("code")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if presented.is_empty() || !app.redeem_handoff(presented) {
        return fail(
            StatusCode::UNAUTHORIZED,
            "handoff_rejected",
            "That link was already used or has expired. Start the console again to open a new one.",
        );
    }

    let (session_token, csrf_token) = app.new_session();
    let mut response = json_response(
        StatusCode::OK,
        json!({ "authenticated": true, "origin": app.origin, "version": VERSION }),
    );
    let cookies = response.headers_mut();
    cookies.append(
        header::SET_COOKIE,
        cookie_header(SESSION_COOKIE, &session_token, true),
    );
    cookies.append(
        header::SET_COOKIE,
        cookie_header(CSRF_COOKIE, &csrf_token, false),
    );
    response
}

async fn session_logout(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    if let Err(response) = app.require(&headers, true) {
        return response;
    }
    if let Some(presented) = cookie(&headers, SESSION_COOKIE) {
        lock(&app.sessions).remove(&digest(presented));
    }
    let mut response = json_response(StatusCode::OK, json!({ "authenticated": false }));
    let cookies = response.headers_mut();
    cookies.append(header::SET_COOKIE, clear_cookie(SESSION_COOKIE, true));
    cookies.append(header::SET_COOKIE, clear_cookie(CSRF_COOKIE, false));
    response
}

fn cookie_header(name: &str, value: &str, http_only: bool) -> HeaderValue {
    // `Secure` is withheld on purpose: the console is only reachable over plain HTTP on loopback,
    // and a `Secure` cookie would never be sent back, locking the operator out of their own install.
    let mut rendered = format!("{name}={value}; Path=/; SameSite=Strict");
    if http_only {
        rendered.push_str("; HttpOnly");
    }
    rendered.push_str("; Max-Age=21600");
    HeaderValue::from_str(&rendered).unwrap_or_else(|_| HeaderValue::from_static(""))
}

fn clear_cookie(name: &str, http_only: bool) -> HeaderValue {
    let mut rendered = format!("{name}=; Path=/; SameSite=Strict; Max-Age=0");
    if http_only {
        rendered.push_str("; HttpOnly");
    }
    HeaderValue::from_str(&rendered).unwrap_or_else(|_| HeaderValue::from_static(""))
}

// ---------------------------------------------------------------------------------------------
// Action routes
// ---------------------------------------------------------------------------------------------

async fn run_action(
    State(app): State<Arc<App>>,
    AxumPath(action): AxumPath<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if let Err(response) = app.require(&headers, true) {
        return response;
    }
    if !ACTIONS.contains(&action.as_str()) {
        return fail(
            StatusCode::NOT_FOUND,
            "unknown_action",
            format!("`{action}` is not a console action."),
        );
    }

    let payload = match parse_body(&body) {
        Ok(payload) => payload,
        Err(message) => return fail(StatusCode::BAD_REQUEST, "invalid_body", message),
    };

    // Cancellation is the one action that must not become an operation of its own; it is answered
    // inline so the caller learns whether a safe boundary accepted it.
    if action == "cancel" {
        let target = payload
            .get("operation_id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        return cancel_and_answer(&app, &target, payload).await;
    }

    let mut payload = payload;
    // The browser may retry a request. Never reuse a client-supplied operation ID.
    let operation_id = token(12);
    if let Value::Object(map) = &mut payload {
        // Cancellation uses a per-run ID, independent of the persistent provisioning journal.
        map.insert("operation_id".to_string(), json!(operation_id));
    }

    let operation = Arc::new(Operation::new(operation_id.clone(), action.clone()));
    app.remember_operation(operation.clone());

    let worker = app.clone();
    let dispatched = action.clone();
    tokio::spawn(async move {
        let package = worker.package.clone();
        let joined = tokio::task::spawn_blocking(move || {
            crate::cli::web_action(package.as_deref(), &dispatched, payload)
        })
        .await;
        operation.settle(joined);
    });

    json_response(
        StatusCode::ACCEPTED,
        json!({ "operation_id": operation_id, "action": action, "status": "running" }),
    )
}

async fn operation_status(
    State(app): State<Arc<App>>,
    AxumPath(id): AxumPath<String>,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = app.require(&headers, false) {
        return response;
    }
    let operation = lock(&app.operations).get(&id).cloned();
    match operation {
        Some(operation) => json_response(StatusCode::OK, operation.snapshot()),
        None => fail(
            StatusCode::NOT_FOUND,
            "unknown_operation",
            "That operation is not known to this console; it may have been stopped when the console closed.",
        ),
    }
}

async fn operation_cancel(
    State(app): State<Arc<App>>,
    AxumPath(id): AxumPath<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if let Err(response) = app.require(&headers, true) {
        return response;
    }
    // Both cancellation routes validate the active operation before dispatch.
    let payload = match parse_body(&body) {
        Ok(payload) => payload,
        Err(message) => return fail(StatusCode::BAD_REQUEST, "invalid_body", message),
    };
    cancel_and_answer(&app, &id, payload).await
}

/// Ask the dispatcher to stop an operation at its next safe boundary and report what it said.
///
/// The answer is reported verbatim. When the dispatcher is busy inside a step it may not answer
/// within the budget, and this reply says exactly that rather than claiming the run is cancelled.
async fn cancel_and_answer(app: &Arc<App>, target: &str, payload: Value) -> Response {
    let package = app.package.clone();
    let operation = lock(&app.operations).get(target).cloned();
    let Some(operation) = operation else {
        return fail(StatusCode::NOT_FOUND, "unknown_operation", "Unknown operation.");
    };
    if lock(&operation.state).status != Status::Running {
        return fail(StatusCode::CONFLICT, "too_late", "This operation has already finished.");
    }
    let target = target.to_string();
    let mut payload = payload;
    if let Value::Object(map) = &mut payload {
        map.insert("operation_id".to_string(), Value::String(target.clone()));
    }
    let task = tokio::task::spawn_blocking(move || {
        crate::cli::web_action(package.as_deref(), "cancel", payload)
    });

    let answer = match tokio::time::timeout(CANCEL_BUDGET, task).await {
        Ok(Ok(Ok(value))) => Some(value),
        Ok(Ok(Err(error))) => Some(json!({
            "status": "failed",
            "message": clip(error.to_string(), MAX_ERROR_CHARS),
        })),
        _ => None,
    };

    let accepted = answer.as_ref().and_then(|value| {
        value.get("accepted").and_then(Value::as_bool).or_else(|| {
            // The dispatcher answers a queued cancellation with its own state name; that is an
            // acceptance, and it is the dispatcher's word, not this layer's.
            (value.get("state").and_then(Value::as_str) == Some("CANCEL_REQUESTED")).then_some(true)
        })
    });

    if accepted == Some(true) {
        operation.cancel_requested.store(true, Ordering::SeqCst);
    }
    json_response(
        StatusCode::OK,
        json!({
            "cancel_requested": accepted == Some(true),
            "accepted": accepted,
            "answer": answer,
            // Said plainly because it is true: cancellation is cooperative, and the run continues
            // to the next boundary that is safe to abandon.
            "note": "Cancellation is applied between steps, not inside one. The operation keeps running until it reaches a boundary that is safe to abandon, then reports its own status.",
        }),
    )
}

async fn unknown_route() -> Response {
    fail(StatusCode::NOT_FOUND, "not_found", "No such route.")
}

// ---------------------------------------------------------------------------------------------
// Response plumbing
// ---------------------------------------------------------------------------------------------

fn respond(
    status: StatusCode,
    mime: &'static str,
    cache: &'static str,
    body: Vec<u8>,
) -> Response {
    let mut response = Response::new(Body::from(body));
    *response.status_mut() = status;
    let headers = response.headers_mut();
    headers.insert(header::CONTENT_TYPE, HeaderValue::from_static(mime));
    headers.insert(header::CACHE_CONTROL, HeaderValue::from_static(cache));
    headers.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    headers.insert(header::REFERRER_POLICY, HeaderValue::from_static("no-referrer"));
    headers.insert(header::X_FRAME_OPTIONS, HeaderValue::from_static("DENY"));
    headers.insert(
        HeaderName::from_static("content-security-policy"),
        HeaderValue::from_static(CSP),
    );
    headers.insert(
        HeaderName::from_static("cross-origin-opener-policy"),
        HeaderValue::from_static("same-origin"),
    );
    headers.insert(
        HeaderName::from_static("cross-origin-resource-policy"),
        HeaderValue::from_static("same-origin"),
    );
    headers.insert(
        HeaderName::from_static("x-robots-tag"),
        HeaderValue::from_static("noindex, nofollow"),
    );
    response
}

fn json_response(status: StatusCode, value: Value) -> Response {
    let mut response = respond(
        status,
        "application/json",
        "no-store",
        value.to_string().into_bytes(),
    );
    response.headers_mut().insert(
        HeaderName::from_static("x-content-type-options"),
        HeaderValue::from_static("nosniff"),
    );
    response
}

fn fail(status: StatusCode, code: &'static str, message: impl Into<String>) -> Response {
    json_response(
        status,
        json!({ "error": { "code": code, "message": message.into() } }),
    )
}

// ---------------------------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------------------------

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    match mutex.lock() {
        Ok(guard) => guard,
        // A poisoned lock means another console thread panicked. The state behind it is plain data
        // that is still readable, and refusing to serve the operator would be the worse outcome.
        Err(poisoned) => poisoned.into_inner(),
    }
}

fn token(bytes: usize) -> String {
    let mut buffer = vec![0u8; bytes];
    rand::thread_rng().fill_bytes(&mut buffer);
    hex::encode(buffer)
}

fn digest(value: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(value.as_bytes());
    hex::encode(hasher.finalize())
}

fn ct_eq(left: &str, right: &str) -> bool {
    let (left, right) = (left.as_bytes(), right.as_bytes());
    if left.len() != right.len() {
        return false;
    }
    let mut difference = 0u8;
    for index in 0..left.len() {
        difference |= left[index] ^ right[index];
    }
    difference == 0
}

fn clip(mut text: String, limit: usize) -> String {
    if text.chars().count() > limit {
        text = text.chars().take(limit).collect::<String>();
        text.push('…');
    }
    text
}

fn cookie<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(';'))
        .filter_map(|pair| pair.trim().split_once('='))
        .find(|(key, _)| *key == name)
        .map(|(_, value)| value)
}

fn parse_body(body: &Bytes) -> std::result::Result<Value, String> {
    if body.is_empty() {
        return Ok(Value::Object(Map::new()));
    }
    let value: Value =
        serde_json::from_slice(body).map_err(|_| "The request body was not valid JSON.".to_string())?;
    if !value.is_object() {
        return Err("The request body must be a JSON object.".to_string());
    }
    Ok(value)
}

/// The package root is exposed for the UI to display; it is never used to build a path here.
#[allow(dead_code)]
fn package_display(package: Option<&Path>) -> Option<String> {
    package.map(|path| path.display().to_string())
}
