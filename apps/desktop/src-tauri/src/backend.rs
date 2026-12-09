use serde::Serialize;
use serde_json::Value;
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::{Duration, Instant},
};
use uuid::Uuid;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(20);
const HEALTH_CHECK_INTERVAL: Duration = Duration::from_millis(150);

const CORE_API_CONNECT_TIMEOUT: Duration = Duration::from_secs(1);
const CORE_API_READ_TIMEOUT: Duration = Duration::from_secs(8);
const CORE_API_MAX_RESPONSE_BYTES: usize = 2 * 1024 * 1024;

#[derive(Clone)]
pub struct BackendState {
    runtime: Arc<Mutex<BackendRuntime>>,
    shutdown_requested: Arc<AtomicBool>,
    database_path: Arc<PathBuf>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum RuntimePhase {
    Starting,
    Ready,
    Unavailable,
}

struct BackendRuntime {
    phase: RuntimePhase,
    child: Option<Child>,
    port: Option<u16>,
    session_token: Option<String>,
    detail: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CoreStatus {
    state: String,
    detail: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CoreApiResponse {
    pub status_code: u16,
    pub payload: Value,
}

impl BackendState {
    pub fn new(database_path: PathBuf) -> Self {
        Self {
            runtime: Arc::new(Mutex::new(BackendRuntime::starting())),
            shutdown_requested: Arc::new(AtomicBool::new(false)),
            database_path: Arc::new(database_path),
        }
    }

    pub fn start_background(&self) -> Result<(), String> {
        let state = self.clone();

        thread::Builder::new()
            .name("kosha-core-supervisor".to_string())
            .spawn(move || {
                let result =
                    BackendRuntime::start(&state.shutdown_requested, state.database_path.as_path());

                let Ok(mut current) = state.runtime.lock() else {
                    return;
                };

                if state.shutdown_requested.load(Ordering::SeqCst) {
                    if let Ok(mut runtime) = result {
                        runtime.shutdown();
                    }

                    current.phase = RuntimePhase::Unavailable;
                    current.detail = Some("Backend startup was cancelled.".to_string());

                    return;
                }

                match result {
                    Ok(runtime) => {
                        *current = runtime;
                    }
                    Err(error) => {
                        eprintln!("[Kosha] Backend startup failed: {error}");
                        *current = BackendRuntime::unavailable(error);
                    }
                }
            })
            .map(|_| ())
            .map_err(|error| format!("Cannot start backend supervisor: {error}"))
    }

    pub fn status(&self) -> CoreStatus {
        match self.runtime.lock() {
            Ok(mut runtime) => runtime.status(),
            Err(_) => CoreStatus {
                state: "unavailable".to_string(),
                detail: Some("Backend runtime state is unavailable.".to_string()),
            },
        }
    }

    pub fn get_ai_runtime(&self) -> Result<CoreApiResponse, String> {
        self.request_core_json("/ai/runtime")
    }

    pub fn get_ai_models(&self) -> Result<CoreApiResponse, String> {
        self.request_core_json("/ai/models")
    }

    pub(crate) fn core_connection(&self) -> Result<(u16, String), String> {
        if self.shutdown_requested.load(Ordering::SeqCst) {
            return Err("Kosha Core is shutting down.".to_string());
        }

        let runtime = self
            .runtime
            .lock()
            .map_err(|_| "Backend runtime state is unavailable.".to_string())?;

        if runtime.phase != RuntimePhase::Ready {
            return Err("Kosha Core is not ready.".to_string());
        }

        let port = runtime
            .port
            .ok_or_else(|| "Kosha Core port is unavailable.".to_string())?;

        let session_token = runtime
            .session_token
            .clone()
            .ok_or_else(|| "Kosha Core session is unavailable.".to_string())?;

        Ok((port, session_token))
    }

    fn request_core_json(&self, path: &str) -> Result<CoreApiResponse, String> {
        if self.shutdown_requested.load(Ordering::SeqCst) {
            return Err("Kosha Core is shutting down.".to_string());
        }

        let (port, session_token) = {
            let runtime = self
                .runtime
                .lock()
                .map_err(|_| "Backend runtime state is unavailable.".to_string())?;

            if runtime.phase != RuntimePhase::Ready {
                return Err("Kosha Core is not ready.".to_string());
            }

            let port = runtime
                .port
                .ok_or_else(|| "Kosha Core port is unavailable.".to_string())?;

            let session_token = runtime
                .session_token
                .clone()
                .ok_or_else(|| "Kosha Core session is unavailable.".to_string())?;

            (port, session_token)
        };

        send_core_json_request(port, &session_token, path)
    }

    pub fn shutdown(&self) {
        self.shutdown_requested.store(true, Ordering::SeqCst);

        if let Ok(mut runtime) = self.runtime.lock() {
            runtime.shutdown();
        }
    }
}

impl BackendRuntime {
    fn starting() -> Self {
        Self {
            phase: RuntimePhase::Starting,
            child: None,
            port: None,
            session_token: None,
            detail: None,
        }
    }

    fn unavailable(error: String) -> Self {
        Self {
            phase: RuntimePhase::Unavailable,
            child: None,
            port: None,
            session_token: None,
            detail: Some(error),
        }
    }

    fn start(shutdown_requested: &AtomicBool, database_path: &Path) -> Result<Self, String> {
        #[cfg(debug_assertions)]
        {
            Self::start_development(shutdown_requested, database_path)
        }

        #[cfg(not(debug_assertions))]
        {
            let _ = (shutdown_requested, database_path);

            Err("Packaged Kosha Core is not configured yet. \
                 Production sidecar packaging is a future milestone."
                .to_string())
        }
    }

    #[cfg(debug_assertions)]
    fn start_development(
        shutdown_requested: &AtomicBool,
        database_path: &Path,
    ) -> Result<Self, String> {
        if shutdown_requested.load(Ordering::SeqCst) {
            return Err("Backend startup was cancelled.".to_string());
        }

        if !database_path.is_absolute() {
            return Err("Kosha database path must be absolute.".to_string());
        }

        let service_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../../services/core")
            .canonicalize()
            .map_err(|error| format!("Cannot locate Kosha Core service directory: {error}"))?;

        #[cfg(target_os = "windows")]
        let python = service_dir.join(".venv").join("Scripts").join("python.exe");

        #[cfg(not(target_os = "windows"))]
        let python = service_dir.join(".venv").join("bin").join("python");

        if !python.is_file() {
            return Err("Kosha Core virtual environment is missing. \
                 Run `uv sync --directory services/core`."
                .to_string());
        }

        let listener = TcpListener::bind(("127.0.0.1", 0))
            .map_err(|error| format!("Cannot allocate backend port: {error}"))?;

        let port = listener
            .local_addr()
            .map_err(|error| format!("Cannot read backend port: {error}"))?
            .port();

        drop(listener);

        let session_token = Uuid::new_v4().to_string();

        let mut command = Command::new(&python);

        command
            .current_dir(&service_dir)
            .arg("-m")
            .arg("uvicorn")
            .arg("kosha_core.main:app")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg(port.to_string())
            .arg("--no-access-log")
            .arg("--log-level")
            .arg("warning")
            .env("KOSHA_APP_NAME", "Kosha Core")
            .env("KOSHA_ENVIRONMENT", "desktop")
            .env("KOSHA_SESSION_TOKEN", &session_token)
            .env("KOSHA_DATABASE_PATH", database_path.as_os_str())
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit());

        let mut child = command
            .spawn()
            .map_err(|error| format!("Failed to launch Kosha Core: {error}"))?;

        let started_at = Instant::now();

        loop {
            if shutdown_requested.load(Ordering::SeqCst) {
                let _ = child.kill();
                let _ = child.wait();

                return Err("Backend startup was cancelled.".to_string());
            }

            match child.try_wait() {
                Ok(Some(status)) => {
                    return Err(format!("Kosha Core exited before becoming ready: {status}"));
                }
                Ok(None) => {}
                Err(error) => {
                    let _ = child.kill();
                    let _ = child.wait();

                    return Err(format!("Cannot monitor Kosha Core: {error}"));
                }
            }

            if Self::check_health(port, &session_token) {
                eprintln!("[Kosha] Kosha Core is ready.");

                return Ok(Self {
                    phase: RuntimePhase::Ready,
                    child: Some(child),
                    port: Some(port),
                    session_token: Some(session_token),
                    detail: None,
                });
            }

            if started_at.elapsed() >= STARTUP_TIMEOUT {
                let _ = child.kill();
                let _ = child.wait();

                return Err("Kosha Core did not become ready within 20 seconds.".to_string());
            }

            thread::sleep(HEALTH_CHECK_INTERVAL);
        }
    }

    fn check_health(port: u16, token: &str) -> bool {
        let address = SocketAddr::from(([127, 0, 0, 1], port));

        let Ok(stream) = TcpStream::connect_timeout(&address, Duration::from_millis(400)) else {
            return false;
        };

        let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));

        let mut stream = BufReader::new(stream);

        let request = format!(
            "GET /health/ready HTTP/1.1\r\n\
             Host: 127.0.0.1\r\n\
             X-Kosha-Session: {token}\r\n\
             Connection: close\r\n\r\n"
        );

        if stream.get_mut().write_all(request.as_bytes()).is_err() {
            return false;
        }

        let mut status_line = String::new();

        if stream.read_line(&mut status_line).is_err() {
            return false;
        }

        status_line.starts_with("HTTP/1.1 200 ") || status_line.starts_with("HTTP/1.0 200 ")
    }

    fn status(&mut self) -> CoreStatus {
        let process_status = self.child.as_mut().map(|child| child.try_wait());

        match process_status {
            Some(Ok(Some(exit_status))) => {
                self.child.take();
                self.port = None;
                self.session_token = None;
                self.phase = RuntimePhase::Unavailable;

                self.detail = Some(format!("Kosha Core exited unexpectedly: {exit_status}"));
            }

            Some(Err(error)) => {
                self.phase = RuntimePhase::Unavailable;

                self.detail = Some(format!("Cannot inspect Kosha Core process: {error}"));
            }

            _ => {}
        }

        if self.phase == RuntimePhase::Ready {
            let healthy = match (self.port, self.session_token.clone()) {
                (Some(port), Some(token)) => Self::check_health(port, &token),
                _ => false,
            };

            if !healthy {
                self.phase = RuntimePhase::Unavailable;
                self.detail = Some("Kosha Core is not responding to health checks.".to_string());
            }
        }

        CoreStatus {
            state: match self.phase {
                RuntimePhase::Starting => "starting",
                RuntimePhase::Ready => "ready",
                RuntimePhase::Unavailable => "unavailable",
            }
            .to_string(),
            detail: self.detail.clone(),
        }
    }

    fn shutdown(&mut self) {
        if let Some(mut child) = self.child.take() {
            eprintln!("[Kosha] Stopping Kosha Core.");

            if child.try_wait().ok().flatten().is_none() {
                let _ = child.kill();
            }

            let _ = child.wait();

            eprintln!("[Kosha] Kosha Core stopped.");
        }

        self.port = None;
        self.session_token = None;
        self.phase = RuntimePhase::Unavailable;
    }
}

fn send_core_json_request(
    port: u16,
    session_token: &str,
    path: &str,
) -> Result<CoreApiResponse, String> {
    if !matches!(path, "/ai/runtime" | "/ai/models") {
        return Err("Core API endpoint is not permitted.".to_string());
    }

    let address = SocketAddr::from(([127, 0, 0, 1], port));

    let mut stream = TcpStream::connect_timeout(&address, CORE_API_CONNECT_TIMEOUT)
        .map_err(|_| "Cannot connect to Kosha Core.".to_string())?;

    stream
        .set_read_timeout(Some(CORE_API_READ_TIMEOUT))
        .map_err(|_| "Cannot configure Kosha Core response timeout.".to_string())?;

    stream
        .set_write_timeout(Some(CORE_API_CONNECT_TIMEOUT))
        .map_err(|_| "Cannot configure Kosha Core request timeout.".to_string())?;

    let request = format!(
        "GET {path} HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Kosha-Session: {session_token}\r\n\
         Accept: application/json\r\n\
         Connection: close\r\n\r\n"
    );

    stream
        .write_all(request.as_bytes())
        .map_err(|_| "Cannot send request to Kosha Core.".to_string())?;

    let mut response = Vec::new();

    stream
        .take((CORE_API_MAX_RESPONSE_BYTES + 1) as u64)
        .read_to_end(&mut response)
        .map_err(|_| "Cannot read the Kosha Core response.".to_string())?;

    if response.len() > CORE_API_MAX_RESPONSE_BYTES {
        return Err("Kosha Core response exceeded the permitted size.".to_string());
    }

    parse_core_http_response(&response)
}

fn parse_core_http_response(response: &[u8]) -> Result<CoreApiResponse, String> {
    let header_end = response
        .windows(4)
        .position(|window| window == b"\r\n\r\n")
        .ok_or_else(|| "Kosha Core returned an invalid HTTP response.".to_string())?;

    let header_bytes = &response[..header_end];

    let header_text = std::str::from_utf8(header_bytes)
        .map_err(|_| "Kosha Core returned invalid HTTP headers.".to_string())?;

    let mut lines = header_text.split("\r\n");

    let status_line = lines
        .next()
        .ok_or_else(|| "Kosha Core omitted its HTTP status.".to_string())?;

    let mut status_parts = status_line.split_whitespace();

    let protocol = status_parts.next().unwrap_or_default();
    let status_code = status_parts
        .next()
        .ok_or_else(|| "Kosha Core returned an invalid HTTP status.".to_string())?
        .parse::<u16>()
        .map_err(|_| "Kosha Core returned an invalid HTTP status.".to_string())?;

    if !matches!(protocol, "HTTP/1.0" | "HTTP/1.1") {
        return Err("Kosha Core returned an unsupported HTTP version.".to_string());
    }

    let mut content_length: Option<usize> = None;

    for line in lines {
        if let Some((name, value)) = line.split_once(':') {
            let header_name = name.trim().to_ascii_lowercase();
            let header_value = value.trim();

            if header_name == "content-length" {
                if content_length.is_some() {
                    return Err("Kosha Core returned duplicate content lengths.".to_string());
                }

                content_length =
                    Some(header_value.parse::<usize>().map_err(|_| {
                        "Kosha Core returned an invalid content length.".to_string()
                    })?);
            }

            if header_name == "transfer-encoding" && header_value.eq_ignore_ascii_case("chunked") {
                return Err("Kosha Core returned an unsupported response encoding.".to_string());
            }
        }
    }

    let body_start = header_end + 4;
    let response_body = &response[body_start..];

    let body = if let Some(expected_length) = content_length {
        if expected_length > CORE_API_MAX_RESPONSE_BYTES {
            return Err("Kosha Core response exceeded the permitted size.".to_string());
        }

        if response_body.len() < expected_length {
            return Err("Kosha Core returned an incomplete response.".to_string());
        }

        &response_body[..expected_length]
    } else {
        response_body
    };

    let payload: Value = serde_json::from_slice(body)
        .map_err(|_| "Kosha Core returned an invalid JSON response.".to_string())?;

    Ok(CoreApiResponse {
        status_code,
        payload,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    fn json_response(status: &str, body: &str) -> Vec<u8> {
        format!(
            "HTTP/1.1 {status}\r\n\
             Content-Type: application/json\r\n\
             Content-Length: {}\r\n\
             Connection: close\r\n\r\n\
             {body}",
            body.len()
        )
        .into_bytes()
    }

    #[test]
    fn parses_successful_json_response() {
        let response = json_response("200 OK", r#"{"provider":"ollama","state":"available"}"#);

        let parsed = parse_core_http_response(&response).unwrap();

        assert_eq!(parsed.status_code, 200);
        assert_eq!(parsed.payload["provider"], "ollama");
        assert_eq!(parsed.payload["state"], "available");
    }

    #[test]
    fn preserves_non_success_status_and_json_body() {
        let response = json_response(
            "503 Service Unavailable",
            r#"{"provider":"ollama","models":[],"error":{"code":"provider_unavailable"}}"#,
        );

        let parsed = parse_core_http_response(&response).unwrap();

        assert_eq!(parsed.status_code, 503);
        assert_eq!(parsed.payload["models"], serde_json::json!([]));
        assert_eq!(parsed.payload["error"]["code"], "provider_unavailable");
    }

    #[test]
    fn rejects_invalid_json_response() {
        let response = json_response("200 OK", "not-json");

        let result = parse_core_http_response(&response);

        assert!(result.is_err());
    }

    #[test]
    fn rejects_unsupported_endpoint() {
        let result = send_core_json_request(11434, "test-secret", "/api/pull");

        assert!(result.is_err());
    }

    #[test]
    fn sends_authenticated_request_to_core_and_accepts_503() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();

        let port = listener.local_addr().unwrap().port();

        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut request = String::new();

            loop {
                let mut line = String::new();

                reader.read_line(&mut line).unwrap();

                if line == "\r\n" || line.is_empty() {
                    break;
                }

                request.push_str(&line);
            }

            assert!(request.starts_with("GET /ai/models HTTP/1.1\r\n"));
            assert!(request.contains("X-Kosha-Session: test-session-secret\r\n"));

            let body =
                r#"{"provider":"ollama","models":[],"error":{"code":"provider_unavailable"}}"#;
            let response = json_response("503 Service Unavailable", body);

            stream.write_all(&response).unwrap();
        });

        let response = send_core_json_request(port, "test-session-secret", "/ai/models").unwrap();

        server.join().unwrap();

        assert_eq!(response.status_code, 503);
        assert_eq!(response.payload["error"]["code"], "provider_unavailable");
    }
}
