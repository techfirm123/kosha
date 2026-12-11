use crate::backend::{BackendState, CoreApiResponse};
use std::{
    fs::{self, File},
    io::{self, Read, Write},
    net::{SocketAddr, TcpStream},
    path::Path,
    time::Duration,
};
use tauri_plugin_dialog::DialogExt;

const MAX_DOCUMENT_SIZE_BYTES: u64 = 100 * 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 2 * 1024 * 1024;
const MAX_HEADER_BYTES: usize = 64 * 1024;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(1);
const WRITE_TIMEOUT: Duration = Duration::from_secs(120);
const READ_TIMEOUT: Duration = Duration::from_secs(120);

const DOCUMENT_EXTENSIONS: &[&str] = &["pdf", "docx", "txt", "md", "markdown"];

const DOCUMENT_LIST_PATH: &str = "/documents?limit=100&offset=0";

pub fn pick_and_import_document(
    app: &tauri::AppHandle,
    backend: &BackendState,
) -> Result<Option<CoreApiResponse>, String> {
    let selected_file = app
        .dialog()
        .file()
        .add_filter("Supported documents", DOCUMENT_EXTENSIONS)
        .blocking_pick_file();

    let Some(selected_file) = selected_file else {
        return Ok(None);
    };

    let selected_path = selected_file
        .into_path()
        .map_err(|error| format!("Cannot resolve the selected document path: {error}"))?;

    send_document_upload(backend, &selected_path).map(Some)
}

pub fn list_documents(backend: &BackendState) -> Result<CoreApiResponse, String> {
    let (port, session_token) = backend.core_connection()?;

    send_document_list_to_core(port, &session_token)
}

fn send_document_upload(backend: &BackendState, path: &Path) -> Result<CoreApiResponse, String> {
    let (port, session_token) = backend.core_connection()?;

    send_document_upload_to_core(port, &session_token, path)
}

fn send_document_upload_to_core(
    port: u16,
    session_token: &str,
    path: &Path,
) -> Result<CoreApiResponse, String> {
    let (filename, file_size) = validate_selected_file(path)?;
    let encoded_filename = encode_query_component(&filename);
    let request_path = format!("/documents?filename={encoded_filename}");

    if !is_allowed_route("POST", &request_path) {
        return Err("Document API endpoint is not permitted.".to_string());
    }

    let file = File::open(path).map_err(|_| "Cannot open the selected document.".to_string())?;

    let opened_metadata = file
        .metadata()
        .map_err(|_| "Cannot inspect the selected document.".to_string())?;

    if !opened_metadata.is_file() || opened_metadata.len() != file_size {
        return Err("The selected document changed before upload.".to_string());
    }

    let mut stream = connect_core(port)?;

    let request_headers = format!(
        "POST {request_path} HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Kosha-Session: {session_token}\r\n\
         Accept: application/json\r\n\
         Content-Type: application/octet-stream\r\n\
         Content-Length: {file_size}\r\n\
         Connection: close\r\n\r\n"
    );

    stream
        .write_all(request_headers.as_bytes())
        .map_err(|_| "Cannot send the document upload request to Kosha Core.".to_string())?;

    let mut bounded_file = file.take(file_size);

    let bytes_sent = io::copy(&mut bounded_file, &mut stream)
        .map_err(|_| "Cannot stream the selected document to Kosha Core.".to_string())?;

    if bytes_sent != file_size {
        return Err("The selected document changed during upload.".to_string());
    }

    stream
        .flush()
        .map_err(|_| "Cannot finish sending the document to Kosha Core.".to_string())?;

    read_core_response(stream)
}

fn send_document_list_to_core(port: u16, session_token: &str) -> Result<CoreApiResponse, String> {
    if !is_allowed_route("GET", DOCUMENT_LIST_PATH) {
        return Err("Document API endpoint is not permitted.".to_string());
    }

    let mut stream = connect_core(port)?;

    let request = format!(
        "GET {DOCUMENT_LIST_PATH} HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Kosha-Session: {session_token}\r\n\
         Accept: application/json\r\n\
         Connection: close\r\n\
         Content-Length: 0\r\n\r\n"
    );

    stream
        .write_all(request.as_bytes())
        .map_err(|_| "Cannot send the document list request to Kosha Core.".to_string())?;

    read_core_response(stream)
}

fn connect_core(port: u16) -> Result<TcpStream, String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));

    let stream = TcpStream::connect_timeout(&address, CONNECT_TIMEOUT)
        .map_err(|_| "Cannot connect to Kosha Core.".to_string())?;

    stream
        .set_read_timeout(Some(READ_TIMEOUT))
        .map_err(|_| "Cannot configure the Kosha Core response timeout.".to_string())?;

    stream
        .set_write_timeout(Some(WRITE_TIMEOUT))
        .map_err(|_| "Cannot configure the Kosha Core request timeout.".to_string())?;

    Ok(stream)
}

fn validate_selected_file(path: &Path) -> Result<(String, u64), String> {
    if !path.is_absolute() {
        return Err("The selected document path must be absolute.".to_string());
    }

    let filename = path
        .file_name()
        .and_then(|value| value.to_str())
        .ok_or_else(|| "The selected document has an invalid filename.".to_string())?;

    if filename.trim().is_empty()
        || filename == "."
        || filename == ".."
        || filename.contains('/')
        || filename.contains('\\')
        || filename.chars().count() > 255
        || filename.chars().any(|character| character.is_control())
    {
        return Err("The selected document has an invalid filename.".to_string());
    }

    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .ok_or_else(|| "The selected file has no supported extension.".to_string())?
        .to_ascii_lowercase();

    if !DOCUMENT_EXTENSIONS.contains(&extension.as_str()) {
        return Err("Only PDF, DOCX, TXT and Markdown files are supported.".to_string());
    }

    let metadata = fs::symlink_metadata(path)
        .map_err(|_| "Cannot inspect the selected document.".to_string())?;

    if metadata.file_type().is_symlink() || !metadata.file_type().is_file() {
        return Err("The selected document must be a regular file.".to_string());
    }

    let file_size = metadata.len();

    if file_size == 0 {
        return Err("Empty documents cannot be imported.".to_string());
    }

    if file_size > MAX_DOCUMENT_SIZE_BYTES {
        return Err("The selected document exceeds the 100 MiB size limit.".to_string());
    }

    Ok((filename.to_string(), file_size))
}

fn encode_query_component(value: &str) -> String {
    let mut encoded = String::with_capacity(value.len());

    for byte in value.as_bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                encoded.push(char::from(*byte));
            }
            _ => {
                encoded.push('%');
                encoded.push_str(&format!("{byte:02X}"));
            }
        }
    }

    encoded
}

fn is_allowed_route(method: &str, path: &str) -> bool {
    if method == "GET" {
        return path == DOCUMENT_LIST_PATH;
    }

    if method != "POST" {
        return false;
    }

    let Some(filename) = path.strip_prefix("/documents?filename=") else {
        return false;
    };

    if filename.is_empty() {
        return false;
    }

    let bytes = filename.as_bytes();
    let mut index = 0;

    while index < bytes.len() {
        let byte = bytes[index];

        let is_unreserved =
            byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~');

        if is_unreserved {
            index += 1;
            continue;
        }

        if byte != b'%' || index + 2 >= bytes.len() {
            return false;
        }

        let Some(high) = hex_value(bytes[index + 1]) else {
            return false;
        };

        let Some(low) = hex_value(bytes[index + 2]) else {
            return false;
        };

        let decoded = (high << 4) | low;

        if decoded < 0x20 || decoded == 0x7f {
            return false;
        }

        index += 3;
    }

    true
}

fn hex_value(value: u8) -> Option<u8> {
    match value {
        b'0'..=b'9' => Some(value - b'0'),
        b'a'..=b'f' => Some(value - b'a' + 10),
        b'A'..=b'F' => Some(value - b'A' + 10),
        _ => None,
    }
}

fn read_core_response(stream: TcpStream) -> Result<CoreApiResponse, String> {
    let maximum_wire_bytes = MAX_RESPONSE_BYTES + MAX_HEADER_BYTES + 1;
    let mut response = Vec::new();

    stream
        .take(maximum_wire_bytes as u64)
        .read_to_end(&mut response)
        .map_err(|_| "Cannot read the Kosha Core response.".to_string())?;

    if response.len() > maximum_wire_bytes {
        return Err("Kosha Core response exceeded the permitted size.".to_string());
    }

    parse_core_http_response(&response)
}

fn parse_core_http_response(response: &[u8]) -> Result<CoreApiResponse, String> {
    let header_end = response
        .windows(4)
        .position(|window| window == b"\r\n\r\n")
        .ok_or_else(|| "Kosha Core returned an invalid HTTP response.".to_string())?;

    if header_end > MAX_HEADER_BYTES {
        return Err("Kosha Core response headers exceeded the permitted size.".to_string());
    }

    let header_text = std::str::from_utf8(&response[..header_end])
        .map_err(|_| "Kosha Core returned invalid HTTP headers.".to_string())?;

    let mut lines = header_text.split("\r\n");

    let status_line = lines
        .next()
        .ok_or_else(|| "Kosha Core omitted its HTTP status.".to_string())?;

    let mut status_parts = status_line.split_whitespace();

    let protocol = status_parts.next().unwrap_or_default();

    if !matches!(protocol, "HTTP/1.0" | "HTTP/1.1") {
        return Err("Kosha Core returned an unsupported HTTP version.".to_string());
    }

    let status_code = status_parts
        .next()
        .ok_or_else(|| "Kosha Core returned an invalid HTTP status.".to_string())?
        .parse::<u16>()
        .map_err(|_| "Kosha Core returned an invalid HTTP status.".to_string())?;

    let mut content_length: Option<usize> = None;

    for line in lines {
        if let Some((name, value)) = line.split_once(':') {
            let name = name.trim().to_ascii_lowercase();
            let value = value.trim();

            if name == "content-length" {
                if content_length.is_some() {
                    return Err("Kosha Core returned duplicate content lengths.".to_string());
                }

                content_length =
                    Some(value.parse::<usize>().map_err(|_| {
                        "Kosha Core returned an invalid content length.".to_string()
                    })?);
            }

            if name == "transfer-encoding" {
                return Err("Kosha Core returned an unsupported response encoding.".to_string());
            }
        }
    }

    let expected_length = content_length
        .ok_or_else(|| "Kosha Core omitted its response content length.".to_string())?;

    if expected_length > MAX_RESPONSE_BYTES {
        return Err("Kosha Core response exceeded the permitted size.".to_string());
    }

    let body_start = header_end + 4;
    let response_body = &response[body_start..];

    if response_body.len() < expected_length {
        return Err("Kosha Core returned an incomplete response.".to_string());
    }

    let payload = serde_json::from_slice(&response_body[..expected_length])
        .map_err(|_| "Kosha Core returned an invalid JSON response.".to_string())?;

    Ok(CoreApiResponse {
        status_code,
        payload,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::{
        io::{BufRead, BufReader},
        net::TcpListener,
        thread,
    };
    use tempfile::tempdir;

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
    fn allows_only_expected_document_routes() {
        assert!(is_allowed_route("GET", DOCUMENT_LIST_PATH));

        assert!(is_allowed_route("POST", "/documents?filename=notes.txt"));

        assert!(!is_allowed_route("GET", "/documents"));
        assert!(!is_allowed_route("DELETE", "/documents"));
        assert!(!is_allowed_route("POST", "/documents"));

        assert!(!is_allowed_route(
            "POST",
            "/documents?filename=notes.txt%0D%0AInjected"
        ));

        assert!(!is_allowed_route(
            "POST",
            "/documents?filename=notes.txt\r\nInjected"
        ));
    }

    #[test]
    fn encodes_query_component_without_losing_unicode() {
        assert_eq!(
            encode_query_component("my notes #1.txt"),
            "my%20notes%20%231.txt"
        );

        assert_eq!(encode_query_component("résumé.txt"), "r%C3%A9sum%C3%A9.txt");
    }

    #[test]
    fn validates_supported_document_file() {
        let temporary = tempdir().unwrap();
        let path = temporary.path().join("notes.txt");

        fs::write(&path, b"document content").unwrap();

        let (filename, size) = validate_selected_file(&path).unwrap();

        assert_eq!(filename, "notes.txt");
        assert_eq!(size, 16);
    }

    #[test]
    fn rejects_unsupported_extension() {
        let temporary = tempdir().unwrap();
        let path = temporary.path().join("program.exe");

        fs::write(&path, b"not a document").unwrap();

        assert!(validate_selected_file(&path).is_err());
    }

    #[test]
    fn rejects_empty_file() {
        let temporary = tempdir().unwrap();
        let path = temporary.path().join("empty.txt");

        fs::write(&path, b"").unwrap();

        assert!(validate_selected_file(&path).is_err());
    }

    #[test]
    fn rejects_oversized_file() {
        let temporary = tempdir().unwrap();
        let path = temporary.path().join("large.txt");

        File::create(&path)
            .unwrap()
            .set_len(MAX_DOCUMENT_SIZE_BYTES + 1)
            .unwrap();

        assert!(validate_selected_file(&path).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn rejects_symbolic_link() {
        let temporary = tempdir().unwrap();
        let original = temporary.path().join("original.txt");
        let link = temporary.path().join("linked.txt");

        fs::write(&original, b"document content").unwrap();
        std::os::unix::fs::symlink(&original, &link).unwrap();

        assert!(validate_selected_file(&link).is_err());
    }

    #[test]
    fn parses_successful_document_response() {
        let body =
            r#"{"id":"20000000-0000-4000-8000-000000000002","original_filename":"notes.txt"}"#;
        let response = json_response("201 Created", body);

        let parsed = parse_core_http_response(&response).unwrap();

        assert_eq!(parsed.status_code, 201);
        assert_eq!(parsed.payload["original_filename"], "notes.txt");
    }

    #[test]
    fn preserves_document_api_error_status() {
        let body =
            r#"{"detail":{"code":"document_already_exists","message":"Duplicate document."}}"#;
        let response = json_response("409 Conflict", body);

        let parsed = parse_core_http_response(&response).unwrap();

        assert_eq!(parsed.status_code, 409);
        assert_eq!(parsed.payload["detail"]["code"], "document_already_exists");
    }

    #[test]
    fn rejects_chunked_response_encoding() {
        let response = b"HTTP/1.1 200 OK\r\n\
                         Transfer-Encoding: chunked\r\n\
                         Content-Type: application/json\r\n\r\n\
                         2\r\n{}\r\n0\r\n\r\n";

        assert!(parse_core_http_response(response).is_err());
    }

    #[test]
    fn rejects_incomplete_response_body() {
        let response = b"HTTP/1.1 200 OK\r\n\
                         Content-Length: 20\r\n\
                         Connection: close\r\n\r\n\
                         {}";

        assert!(parse_core_http_response(response).is_err());
    }

    #[test]
    fn sends_authenticated_document_upload() {
        let temporary = tempdir().unwrap();
        let path = temporary.path().join("my notes #1.txt");
        let content = b"Kosha document upload integration test.";

        fs::write(&path, content).unwrap();

        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();

        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());

            let mut request_line = String::new();
            reader.read_line(&mut request_line).unwrap();

            let mut headers = String::new();
            let mut content_length = 0usize;

            loop {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();

                if line == "\r\n" || line.is_empty() {
                    break;
                }

                if line.to_ascii_lowercase().starts_with("content-length:") {
                    content_length = line.split_once(':').unwrap().1.trim().parse().unwrap();
                }

                headers.push_str(&line);
            }

            let mut body = vec![0u8; content_length];
            reader.read_exact(&mut body).unwrap();

            assert_eq!(
                request_line,
                "POST /documents?filename=my%20notes%20%231.txt HTTP/1.1\r\n"
            );

            assert!(headers.contains("X-Kosha-Session: test-session-secret\r\n"));
            assert!(headers.contains("Content-Type: application/octet-stream\r\n"));
            assert_eq!(body, content);

            let body = json!({
                "id": "20000000-0000-4000-8000-000000000002",
                "original_filename": "my notes #1.txt"
            })
            .to_string();

            stream
                .write_all(&json_response("201 Created", &body))
                .unwrap();
        });

        let response = send_document_upload_to_core(port, "test-session-secret", &path).unwrap();

        server.join().unwrap();

        assert_eq!(response.status_code, 201);
        assert_eq!(response.payload["original_filename"], "my notes #1.txt");
    }

    #[test]
    fn sends_authenticated_document_list_request() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();

        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());

            let mut request_line = String::new();
            reader.read_line(&mut request_line).unwrap();

            let mut headers = String::new();

            loop {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();

                if line == "\r\n" || line.is_empty() {
                    break;
                }

                headers.push_str(&line);
            }

            assert_eq!(
                request_line,
                "GET /documents?limit=100&offset=0 HTTP/1.1\r\n"
            );

            assert!(headers.contains("X-Kosha-Session: test-session-secret\r\n"));

            let body = r#"{"items":[],"total":0,"limit":100,"offset":0}"#;

            stream.write_all(&json_response("200 OK", body)).unwrap();
        });

        let response = send_document_list_to_core(port, "test-session-secret").unwrap();

        server.join().unwrap();

        assert_eq!(response.status_code, 200);
        assert_eq!(response.payload["total"], 0);
    }
}
