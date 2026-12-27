use std::fs;
use std::path::Path;
use std::sync::Arc;

use axum::body::Body;
use axum::extract::{Query, State};
use axum::http::{header, HeaderMap, HeaderValue, Method, StatusCode, Uri};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::Router;
use serde::Deserialize;
use serde_json::{json, Value};

use crate::archive::{
    list_minute_snapshots, list_snapshots, normalize_minute_id, read_minute_snapshot, status_json, AppState,
};
use crate::compare::{compare_snapshot, rolled_minute_compare};

#[derive(Deserialize)]
struct IdQuery {
    id: Option<String>,
}

#[derive(Deserialize)]
struct DayQuery {
    day: Option<String>,
}

pub fn router(state: Arc<AppState>) -> Router {
    Router::new()
        .route("/api/status", get(api_status))
        .route("/api/snapshots", get(api_snapshots))
        .route("/api/compare", get(api_compare))
        .route("/api/minute/snapshots", get(api_minute_snapshots))
        .route("/api/minute/rolled", get(api_minute_rolled))
        .route("/api/minute/compare", get(api_minute_compare))
        .route("/api/minute/snapshot", get(api_minute_snapshot))
        .route("/README.md", get(send_readme))
        .route("/docs", get(send_readme))
        .route("/docs/", get(send_readme))
        .fallback(static_or_pages)
        .with_state(state)
}

fn json_response(obj: Value, code: StatusCode) -> Response {
    let body = serde_json::to_vec(&obj).unwrap_or_else(|_| b"{\"error\":\"encode failed\"}".to_vec());
    Response::builder()
        .status(code)
        .header(header::CONTENT_TYPE, "application/json; charset=utf-8")
        .header(header::CONTENT_LENGTH, body.len())
        .header(header::CACHE_CONTROL, "no-store")
        .body(Body::from(body))
        .unwrap()
}

async fn api_status(State(state): State<Arc<AppState>>) -> Response {
    json_response(status_json(&state), StatusCode::OK)
}

async fn api_snapshots(State(state): State<Arc<AppState>>) -> Response {
    json_response(
        json!({"archiveDir": state.cfg.archive_dir, "snapshots": list_snapshots(&state)}),
        StatusCode::OK,
    )
}

async fn api_minute_snapshots(State(state): State<Arc<AppState>>) -> Response {
    json_response(
        json!({
            "archiveDir": state.minute_archive_dir().to_string_lossy(),
            "snapshots": list_minute_snapshots(&state),
        }),
        StatusCode::OK,
    )
}

async fn api_compare(State(state): State<Arc<AppState>>, Query(query): Query<IdQuery>) -> Response {
    let sid = query.id.unwrap_or_default();
    match compare_snapshot(&state, &sid, false) {
        Ok(value) => json_response(value, StatusCode::OK),
        Err(err) if err == "FileNotFoundError" || err.starts_with("FileNotFoundError") => {
            json_response(json!({"error": "snapshot not found"}), StatusCode::NOT_FOUND)
        }
        Err(err) => json_response(json!({"error": err}), StatusCode::INTERNAL_SERVER_ERROR),
    }
}

async fn api_minute_compare(State(state): State<Arc<AppState>>, Query(query): Query<IdQuery>) -> Response {
    let sid = query.id.unwrap_or_default();
    if let Err(_) = normalize_minute_id(&sid) {
        return json_response(json!({"error": "invalid snapshot id"}), StatusCode::BAD_REQUEST);
    }
    match compare_snapshot(&state, &sid, true) {
        Ok(value) => json_response(value, StatusCode::OK),
        Err(err) if err == "invalid snapshot id" => {
            json_response(json!({"error": "invalid snapshot id"}), StatusCode::BAD_REQUEST)
        }
        Err(err) if err == "FileNotFoundError" || err.starts_with("FileNotFoundError") => {
            json_response(json!({"error": "snapshot not found"}), StatusCode::NOT_FOUND)
        }
        Err(err) => json_response(json!({"error": err}), StatusCode::INTERNAL_SERVER_ERROR),
    }
}

async fn api_minute_snapshot(State(state): State<Arc<AppState>>, Query(query): Query<IdQuery>) -> Response {
    let sid = query.id.unwrap_or_default();
    match read_minute_snapshot(&state, &sid) {
        Ok(value) => json_response(value, StatusCode::OK),
        Err(err) if err == "invalid snapshot id" => {
            json_response(json!({"error": "invalid snapshot id"}), StatusCode::BAD_REQUEST)
        }
        Err(err) if err == "FileNotFoundError" || err.starts_with("FileNotFoundError") => {
            json_response(json!({"error": "snapshot not found"}), StatusCode::NOT_FOUND)
        }
        Err(err) => json_response(json!({"error": err}), StatusCode::INTERNAL_SERVER_ERROR),
    }
}

async fn api_minute_rolled(State(state): State<Arc<AppState>>, Query(query): Query<DayQuery>) -> Response {
    let day = query.day.filter(|s| !s.is_empty());
    match rolled_minute_compare(&state, day.as_deref()) {
        Ok(value) => json_response(value, StatusCode::OK),
        Err(err) if err == "invalid day" => json_response(json!({"error": "invalid day"}), StatusCode::BAD_REQUEST),
        Err(err) => json_response(json!({"error": err}), StatusCode::INTERNAL_SERVER_ERROR),
    }
}

async fn send_readme(State(state): State<Arc<AppState>>) -> Response {
    let path = state.resource_root.join("README.md");
    match fs::read(&path) {
        Ok(body) => Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, "text/plain; charset=utf-8")
            .header(header::CONTENT_LENGTH, body.len())
            .header(header::CACHE_CONTROL, "no-cache")
            .body(Body::from(body))
            .unwrap(),
        Err(_) => text_error(StatusCode::NOT_FOUND, "README not found"),
    }
}

async fn static_or_pages(
    State(state): State<Arc<AppState>>,
    method: Method,
    uri: Uri,
) -> Response {
    if method != Method::GET && method != Method::HEAD {
        return text_error(StatusCode::METHOD_NOT_ALLOWED, "method not allowed");
    }
    let mut path = uri.path().to_string();
    if path == "/" {
        path = "/index.html".into();
    } else if path == "/debugger" || path == "/debugger/" {
        path = "/debugger.html".into();
    }
    serve_static(&state, &path, method == Method::HEAD)
}

fn serve_static(state: &AppState, url_path: &str, head_only: bool) -> Response {
    let static_root = state.resource_root.join("static");
    let rel = url_path.trim_start_matches('/');
    if rel.contains('\0') {
        return text_error(StatusCode::NOT_FOUND, "not found");
    }
    let candidate = static_root.join(rel);
    let Ok(root) = fs::canonicalize(&static_root) else {
        return text_error(StatusCode::NOT_FOUND, "not found");
    };
    let path = match fs::canonicalize(&candidate) {
        Ok(path) => path,
        Err(_) => return text_error(StatusCode::NOT_FOUND, "not found"),
    };
    if path != root && !path.starts_with(&root) {
        return text_error(StatusCode::NOT_FOUND, "not found");
    }
    if path.is_dir() {
        let index = path.join("index.html");
        if index.is_file() {
            return serve_file(&index, head_only);
        }
        return text_error(StatusCode::NOT_FOUND, "not found");
    }
    if !path.is_file() {
        return text_error(StatusCode::NOT_FOUND, "not found");
    }
    serve_file(&path, head_only)
}

fn serve_file(path: &Path, head_only: bool) -> Response {
    let Ok(body) = fs::read(path) else {
        return text_error(StatusCode::NOT_FOUND, "not found");
    };
    let mime = mime_guess::from_path(path).first_or_octet_stream();
    let builder = Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, mime.as_ref())
        .header(header::CONTENT_LENGTH, body.len())
        .header(header::CACHE_CONTROL, "no-cache");
    if head_only {
        builder.body(Body::empty()).unwrap()
    } else {
        builder.body(Body::from(body)).unwrap()
    }
}

fn text_error(status: StatusCode, message: &str) -> Response {
    let mut headers = HeaderMap::new();
    headers.insert(header::CONTENT_TYPE, HeaderValue::from_static("text/plain; charset=utf-8"));
    headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-cache"));
    (status, headers, message.to_string()).into_response()
}
