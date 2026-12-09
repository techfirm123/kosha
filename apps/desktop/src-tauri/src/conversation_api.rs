use crate::backend::{BackendState, CoreApiResponse};
use serde_json::json;
use std::{
    io::{Read, Write},
    net::{SocketAddr, TcpStream},
    time::Duration,
};
use uuid::Uuid;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(1);
const READ_TIMEOUT: Duration = Duration::from_secs(8);
const WRITE_TIMEOUT: Duration = Duration::from_secs(2);
const MAX_RESPONSE_BYTES: usize = 2 * 1024 * 1024;
const MAX_HEADER_BYTES: usize = 64 * 1024;

pub fn list_conversations(backend: &BackendState) -> Result<CoreApiResponse, String> {
    request_core_json(backend, "GET", "/conversations?limit=100&offset=0", None)
}

pub fn create_conversation(backend: &BackendState) -> Result<CoreApiResponse, String> {
    request_core_json(backend, "POST", "/conversations", Some(b"{}"))
}

pub fn list_conversation_messages(
    backend: &BackendState,
    conversation_id: &str,
) -> Result<CoreApiResponse, String> {
    let conversation_id = normalize_conversation_id(conversation_id)?;

    let path = format!("/conversations/{conversation_id}/messages?limit=100");

    request_core_json(backend, "GET", &path, None)
}

pub fn rename_conversation(
    backend: &BackendState,
    conversation_id: &str,
    title: &str,
) -> Result<CoreApiResponse, String> {
    let conversation_id = normalize_conversation_id(conversation_id)?;
    let normalized_title = title.trim();

    if normalized_title.is_empty() {
        return Err("Conversation title must not be empty.".to_string());
    }

    if normalized_title.chars().count() > 120 {
        return Err("Conversation title cannot exceed 120 characters.".to_string());
    }

    let body = serde_json::to_vec(&json!({
        "title": normalized_title
    }))
    .map_err(|_| "Cannot encode conversation title.".to_string())?;

    let path = format!("/conversations/{conversation_id}/title");

    request_core_json(backend, "PATCH", &path, Some(&body))
}

fn normalize_conversation_id(value: &str) -> Result<String, String> {
    Uuid::parse_str(value)
        .map(|id| id.to_string())
        .map_err(|_| "Conversation ID must be a valid UUID.".to_string())
}

fn is_allowed_route(method: &str, path: &str) -> bool {
    match method {
        "GET" => path == "/conversations?limit=100&offset=0" || is_conversation_messages_path(path),
        "POST" => path == "/conversations",
        "PATCH" => is_conversation_title_path(path),
        _ => false,
    }
}

fn is_conversation_messages_path(path: &str) -> bool {
    let Some(id_path) = path.strip_suffix("/messages?limit=100") else {
        return false;
    };

    let Some(id) = id_path.strip_prefix("/conversations/") else {
        return false;
    };

    Uuid::parse_str(id).is_ok()
}

fn is_conversation_title_path(path: &str) -> bool {
    let Some(id_path) = path.strip_suffix("/title") else {
        return false;
    };

    let Some(id) = id_path.strip_prefix("/conversations/") else {
        return false;
    };

    Uuid::parse_str(id).is_ok()
}

fn request_core_json(
    backend: &BackendState,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
) -> Result<CoreApiResponse, String> {
    if !is_allowed_route(method, path) {
        return Err("Core API endpoint is not permitted.".to_string());
    }

    let (port, session_token) = backend.core_connection()?;
    send_authenticated_json_request(port, &session_token, method, path, body)
}

fn send_authenticated_json_request(
    port: u16,
    session_token: &str,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
) -> Result<CoreApiResponse, String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));

    let mut stream = TcpStream::connect_timeout(&address, CONNECT_TIMEOUT)
        .map_err(|_| "Cannot connect to Kosha Core.".to_string())?;

    stream
        .set_read_timeout(Some(READ_TIMEOUT))
        .map_err(|_| "Cannot configure Kosha Core response timeout.".to_string())?;

    stream
        .set_write_timeout(Some(WRITE_TIMEOUT))
        .map_err(|_| "Cannot configure Kosha Core request timeout.".to_string())?;

    let body_length = body.map_or(0, <[u8]>::len);

    let mut headers = format!(
        "{method} {path} HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Kosha-Session: {session_token}\r\n\
         Accept: application/json\r\n\
         Connection: close\r\n\
         Content-Length: {body_length}\r\n"
    );

    if body.is_some() {
        headers.push_str("Content-Type: application/json\r\n");
    }

    headers.push_str("\r\n");

    stream
        .write_all(headers.as_bytes())
        .map_err(|_| "Cannot send request to Kosha Core.".to_string())?;

    if let Some(body) = body {
        stream
            .write_all(body)
            .map_err(|_| "Cannot send request body to Kosha Core.".to_string())?;
    }

    let max_response = MAX_RESPONSE_BYTES + MAX_HEADER_BYTES + 1;
    let mut response = Vec::new();

    stream
        .take(max_response as u64)
        .read_to_end(&mut response)
        .map_err(|_| "Cannot read the Kosha Core response.".to_string())?;

    if response.len() > max_response {
        return Err("Kosha Core response exceeded the permitted size.".to_string());
    }

    parse_json_response(&response)
}

fn parse_json_response(response: &[u8]) -> Result<CoreApiResponse, String> {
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

    let mut content_length = None;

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

    let payload: serde_json::Value = serde_json::from_slice(&response_body[..expected_length])
        .map_err(|_| "Kosha Core returned an invalid JSON response.".to_string())?;

    Ok(CoreApiResponse {
        status_code,
        payload,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader},
        net::TcpListener,
        thread,
    };

    const TEST_CONVERSATION_ID: &str = "20000000-0000-4000-8000-000000000002";

    #[test]
    fn allows_only_the_expected_conversation_routes() {
        assert!(is_allowed_route("GET", "/conversations?limit=100&offset=0"));

        assert!(is_allowed_route("POST", "/conversations"));

        assert!(is_allowed_route(
            "GET",
            &format!("/conversations/{TEST_CONVERSATION_ID}/messages?limit=100")
        ));

        assert!(is_allowed_route(
            "PATCH",
            &format!("/conversations/{TEST_CONVERSATION_ID}/title")
        ));

        assert!(!is_allowed_route("GET", "/conversations"));
        assert!(!is_allowed_route("POST", "/api/pull"));
        assert!(!is_allowed_route("DELETE", "/conversations"));
        assert!(!is_allowed_route(
            "GET",
            "/conversations/not-a-uuid/messages?limit=100"
        ));
    }

    #[test]
    fn rejects_invalid_conversation_identifier() {
        assert!(normalize_conversation_id("not-a-uuid").is_err());
    }

    #[test]
    fn sends_authenticated_create_request() {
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

            assert_eq!(request_line, "POST /conversations HTTP/1.1\r\n");
            assert!(headers.contains("X-Kosha-Session: test-session-secret\r\n"));
            assert_eq!(body, b"{}");

            let response_body =
                br#"{"id":"20000000-0000-4000-8000-000000000002","title":"New conversation"}"#;
            let response = format!(
                "HTTP/1.1 201 Created\r\n\
                 Content-Type: application/json\r\n\
                 Content-Length: {}\r\n\
                 Connection: close\r\n\r\n",
                response_body.len()
            );

            stream.write_all(response.as_bytes()).unwrap();
            stream.write_all(response_body).unwrap();
        });

        let result = send_authenticated_json_request(
            port,
            "test-session-secret",
            "POST",
            "/conversations",
            Some(b"{}"),
        )
        .unwrap();

        server.join().unwrap();

        assert_eq!(result.status_code, 201);
        assert_eq!(result.payload["title"], "New conversation");
    }
}
