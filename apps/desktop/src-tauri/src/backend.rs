use serde::Serialize;
use std::{
    io::{BufRead, BufReader, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};
use uuid::Uuid;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(20);
const HEALTH_CHECK_INTERVAL: Duration = Duration::from_millis(150);

#[derive(Clone)]
pub struct BackendState {
    runtime: Arc<Mutex<BackendRuntime>>,
    shutdown_requested: Arc<AtomicBool>,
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

impl BackendState {
    pub fn new() -> Self {
        Self {
            runtime: Arc::new(Mutex::new(BackendRuntime::starting())),
            shutdown_requested: Arc::new(AtomicBool::new(false)),
        }
    }

    pub fn start_background(&self) -> Result<(), String> {
        let state = self.clone();

        thread::Builder::new()
            .name("kosha-core-supervisor".to_string())
            .spawn(move || {
                let result =
                    BackendRuntime::start(&state.shutdown_requested);

                let Ok(mut current) = state.runtime.lock() else {
                    return;
                };

                if state.shutdown_requested.load(Ordering::SeqCst) {
                    if let Ok(mut runtime) = result {
                        runtime.shutdown();
                    }

                    current.phase = RuntimePhase::Unavailable;
                    current.detail =
                        Some("Backend startup was cancelled.".to_string());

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
            .map_err(|error| {
                format!("Cannot start backend supervisor: {error}")
            })
    }

    pub fn status(&self) -> CoreStatus {
        match self.runtime.lock() {
            Ok(mut runtime) => runtime.status(),
            Err(_) => CoreStatus {
                state: "unavailable".to_string(),
                detail: Some(
                    "Backend runtime state is unavailable.".to_string(),
                ),
            },
        }
    }

    pub fn shutdown(&self) {
        self.shutdown_requested
            .store(true, Ordering::SeqCst);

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

    fn start(
        shutdown_requested: &AtomicBool,
    ) -> Result<Self, String> {
        #[cfg(debug_assertions)]
        {
            Self::start_development(shutdown_requested)
        }

        #[cfg(not(debug_assertions))]
        {
            let _ = shutdown_requested;

            Err(
                "Packaged Kosha Core is not configured yet. \
                 Production sidecar packaging is a future milestone."
                    .to_string(),
            )
        }
    }

    #[cfg(debug_assertions)]
    fn start_development(
        shutdown_requested: &AtomicBool,
    ) -> Result<Self, String> {
        if shutdown_requested.load(Ordering::SeqCst) {
            return Err("Backend startup was cancelled.".to_string());
        }

        let service_dir =
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("../../../services/core")
                .canonicalize()
                .map_err(|error| {
                    format!(
                        "Cannot locate Kosha Core service directory: {error}"
                    )
                })?;

        #[cfg(target_os = "windows")]
        let python = service_dir
            .join(".venv")
            .join("Scripts")
            .join("python.exe");

        #[cfg(not(target_os = "windows"))]
        let python = service_dir
            .join(".venv")
            .join("bin")
            .join("python");

        if !python.is_file() {
            return Err(
                "Kosha Core virtual environment is missing. \
                 Run `uv sync --directory services/core`."
                    .to_string(),
            );
        }

        let listener =
            TcpListener::bind(("127.0.0.1", 0))
                .map_err(|error| {
                    format!("Cannot allocate backend port: {error}")
                })?;

        let port = listener
            .local_addr()
            .map_err(|error| {
                format!("Cannot read backend port: {error}")
            })?
            .port();

        // The port is released immediately before starting Uvicorn.
        // If another process takes it, the health check will fail and
        // the child process will be cleaned up.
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
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit());

        let mut child = command.spawn().map_err(|error| {
            format!("Failed to launch Kosha Core: {error}")
        })?;

        let started_at = Instant::now();

        loop {
            if shutdown_requested.load(Ordering::SeqCst) {
                let _ = child.kill();
                let _ = child.wait();

                return Err("Backend startup was cancelled.".to_string());
            }

            match child.try_wait() {
                Ok(Some(status)) => {
                    return Err(format!(
                        "Kosha Core exited before becoming ready: {status}"
                    ));
                }
                Ok(None) => {}
                Err(error) => {
                    let _ = child.kill();
                    let _ = child.wait();

                    return Err(format!(
                        "Cannot monitor Kosha Core: {error}"
                    ));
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

                return Err(
                    "Kosha Core did not become ready within 20 seconds."
                        .to_string(),
                );
            }

            thread::sleep(HEALTH_CHECK_INTERVAL);
        }
    }

    fn check_health(port: u16, token: &str) -> bool {
        let address =
            SocketAddr::from(([127, 0, 0, 1], port));

        let Ok(stream) =
            TcpStream::connect_timeout(
                &address,
                Duration::from_millis(400),
            )
        else {
            return false;
        };

        let _ = stream.set_read_timeout(
            Some(Duration::from_secs(2)),
        );

        let mut stream = BufReader::new(stream);

        let request = format!(
            "GET /health/ready HTTP/1.1\r\n\
             Host: 127.0.0.1\r\n\
             X-Kosha-Session: {token}\r\n\
             Connection: close\r\n\r\n"
        );

        if stream
            .get_mut()
            .write_all(request.as_bytes())
            .is_err()
        {
            return false;
        }

        let mut status_line = String::new();

        if stream.read_line(&mut status_line).is_err() {
            return false;
        }

        status_line.starts_with("HTTP/1.1 200 ")
            || status_line.starts_with("HTTP/1.0 200 ")
    }

    fn status(&mut self) -> CoreStatus {
        let process_status =
            self.child.as_mut().map(|child| child.try_wait());

        match process_status {
            Some(Ok(Some(exit_status))) => {
                self.child.take();
                self.port = None;
                self.session_token = None;
                self.phase = RuntimePhase::Unavailable;

                self.detail = Some(format!(
                    "Kosha Core exited unexpectedly: {exit_status}"
                ));
            }

            Some(Err(error)) => {
                self.phase = RuntimePhase::Unavailable;

                self.detail = Some(format!(
                    "Cannot inspect Kosha Core process: {error}"
                ));
            }

            _ => {}
        }

        if self.phase == RuntimePhase::Ready {
            let healthy =
                match (self.port, self.session_token.clone()) {
                    (Some(port), Some(token)) => {
                        Self::check_health(port, &token)
                    }
                    _ => false,
                };

            if !healthy {
                self.phase = RuntimePhase::Unavailable;
                self.detail = Some(
                    "Kosha Core is not responding to health checks."
                        .to_string(),
                );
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

            // Force-terminate the managed development process and
            // wait for it so it is reaped by the operating system.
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