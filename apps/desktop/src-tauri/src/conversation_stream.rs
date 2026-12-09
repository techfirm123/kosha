use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    io::{BufReader, Read, Write},
    net::{SocketAddr, TcpStream},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::Duration,
};
use tauri::{AppHandle, Emitter};
use uuid::Uuid;

pub const CONVERSATION_STREAM_EVENT: &str = "conversation-stream-event";

const CORE_API_CONNECT_TIMEOUT: Duration = Duration::from_secs(1);
const CORE_API_WRITE_TIMEOUT: Duration = Duration::from_secs(5);
const CORE_API_READ_TIMEOUT: Duration = Duration::from_millis(200);

const MAX_REQUEST_CONTENT_CHARACTERS: usize = 65_536;
const MAX_MODEL_NAME_CHARACTERS: usize = 160;

const MAX_HTTP_HEADER_BYTES: usize = 64 * 1024;
const MAX_HTTP_LINE_BYTES: usize = 16 * 1024;
const MAX_ERROR_BODY_BYTES: usize = 64 * 1024;

const MAX_STREAM_RESPONSE_BYTES: usize = 16 * 1024 * 1024;
const MAX_NDJSON_EVENT_BYTES: usize = 5 * 1024 * 1024;

#[derive(Clone, Default)]
pub struct ConversationStreamManager {
    active: Arc<Mutex<HashMap<String, Arc<AtomicBool>>>>,
}

pub struct ConversationStreamInput {
    pub request_id: String,
    pub conversation_id: String,
    pub content: String,
    pub model: String,
}

#[derive(Clone)]
struct ConversationStreamRequest {
    request_id: String,
    conversation_id: String,
    content: String,
    model: String,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct ConversationStreamEnvelope {
    request_id: String,
    event: Value,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum BridgeError {
    Cancelled,
    Connection,
    InvalidResponse,
    ResponseTooLarge,
    EventDelivery,
}

impl BridgeError {
    fn as_event(self) -> Value {
        let (code, message) = match self {
            Self::Cancelled => (
                "stream_cancelled",
                "The conversation response was cancelled.",
            ),
            Self::Connection => (
                "core_connection_failed",
                "Kosha could not connect to its Core service.",
            ),
            Self::InvalidResponse => (
                "invalid_core_stream",
                "Kosha Core returned an invalid streaming response.",
            ),
            Self::ResponseTooLarge => (
                "core_response_too_large",
                "The Core response exceeded the allowed size.",
            ),
            Self::EventDelivery => (
                "stream_delivery_failed",
                "Kosha could not deliver the conversation response.",
            ),
        };

        json!({
            "type": "bridge_error",
            "error": {
                "code": code,
                "message": message
            }
        })
    }
}

#[derive(Debug)]
struct HttpResponseHead {
    status_code: u16,
    headers: HashMap<String, String>,
    content_length: Option<usize>,
    chunked: bool,
}

impl ConversationStreamManager {
    pub fn start(
        &self,
        app: AppHandle,
        port: u16,
        session_token: String,
        input: ConversationStreamInput,
    ) -> Result<String, String> {
        if session_token.is_empty() {
            return Err("Kosha Core session is unavailable.".to_string());
        }

        if port == 0 {
            return Err("Kosha Core port is unavailable.".to_string());
        }

        let request = build_request(
            input.request_id,
            input.conversation_id,
            input.content,
            input.model,
        )?;

        let request_id = request.request_id.clone();
        let cancellation = Arc::new(AtomicBool::new(false));

        {
            let mut active = self
                .active
                .lock()
                .map_err(|_| "Conversation stream state is unavailable.".to_string())?;

            if active.contains_key(&request_id) {
                return Err(
                    "A conversation stream with this request ID is already active.".to_string(),
                );
            }

            active.insert(request_id.clone(), cancellation.clone());
        }

        let manager = self.clone();
        let worker_request_id = request_id.clone();

        let spawn_result = thread::Builder::new()
            .name(format!("kosha-chat-{}", &request_id[..8]))
            .spawn(move || {
                let event_request_id = worker_request_id.clone();

                let mut emit_event = |event: Value| {
                    app.emit(
                        CONVERSATION_STREAM_EVENT,
                        ConversationStreamEnvelope {
                            request_id: event_request_id.clone(),
                            event,
                        },
                    )
                    .map_err(|_| BridgeError::EventDelivery)
                };

                let result = relay_core_stream(
                    port,
                    &session_token,
                    &request,
                    &cancellation,
                    &mut emit_event,
                );

                match result {
                    Ok(()) => {}
                    Err(BridgeError::Cancelled) => {
                        let _ = emit_event(json!({
                            "type": "cancelled"
                        }));
                    }
                    Err(BridgeError::EventDelivery) => {}
                    Err(error) => {
                        let _ = emit_event(error.as_event());
                    }
                }

                manager.finish(&worker_request_id);
            });

        if let Err(error) = spawn_result {
            self.finish(&request_id);

            return Err(format!("Cannot start conversation stream worker: {error}"));
        }

        Ok(request_id)
    }

    pub fn cancel(&self, request_id: &str) -> Result<(), String> {
        let cancellation = {
            let active = self
                .active
                .lock()
                .map_err(|_| "Conversation stream state is unavailable.".to_string())?;

            active.get(request_id).cloned()
        };

        let Some(cancellation) = cancellation else {
            return Err("Conversation stream is not active.".to_string());
        };

        cancellation.store(true, Ordering::SeqCst);

        Ok(())
    }

    pub fn shutdown(&self) {
        if let Ok(active) = self.active.lock() {
            for cancellation in active.values() {
                cancellation.store(true, Ordering::SeqCst);
            }
        }
    }

    fn finish(&self, request_id: &str) {
        if let Ok(mut active) = self.active.lock() {
            active.remove(request_id);
        }
    }
}

fn build_request(
    request_id: String,
    conversation_id: String,
    content: String,
    model: String,
) -> Result<ConversationStreamRequest, String> {
    let request_id = Uuid::parse_str(&request_id)
        .map_err(|_| "Conversation stream request ID must be a UUID.".to_string())?
        .to_string();

    let conversation_id = Uuid::parse_str(&conversation_id)
        .map_err(|_| "Conversation ID must be a UUID.".to_string())?
        .to_string();

    if content.trim().is_empty() {
        return Err("Conversation message content must not be empty.".to_string());
    }

    if content.chars().count() > MAX_REQUEST_CONTENT_CHARACTERS {
        return Err("Conversation message exceeds the allowed size.".to_string());
    }

    let model = model.trim().to_string();

    if model.is_empty() {
        return Err("A model must be selected.".to_string());
    }

    if model.chars().count() > MAX_MODEL_NAME_CHARACTERS {
        return Err("Model name exceeds the allowed size.".to_string());
    }

    Ok(ConversationStreamRequest {
        request_id,
        conversation_id,
        content,
        model,
    })
}

fn relay_core_stream<F>(
    port: u16,
    session_token: &str,
    request: &ConversationStreamRequest,
    cancellation: &AtomicBool,
    mut on_event: F,
) -> Result<(), BridgeError>
where
    F: FnMut(Value) -> Result<(), BridgeError>,
{
    if cancellation.load(Ordering::SeqCst) {
        return Err(BridgeError::Cancelled);
    }

    let address = SocketAddr::from(([127, 0, 0, 1], port));

    let mut stream = TcpStream::connect_timeout(&address, CORE_API_CONNECT_TIMEOUT)
        .map_err(|_| BridgeError::Connection)?;

    stream
        .set_read_timeout(Some(CORE_API_READ_TIMEOUT))
        .map_err(|_| BridgeError::Connection)?;

    stream
        .set_write_timeout(Some(CORE_API_WRITE_TIMEOUT))
        .map_err(|_| BridgeError::Connection)?;

    let path = format!("/conversations/{}/messages/stream", request.conversation_id);

    let body = serde_json::to_vec(&json!({
        "content": request.content,
        "model": request.model
    }))
    .map_err(|_| BridgeError::InvalidResponse)?;

    let headers = format!(
        "POST {path} HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Kosha-Session: {session_token}\r\n\
         Accept: application/x-ndjson\r\n\
         Content-Type: application/json\r\n\
         Content-Length: {}\r\n\
         Connection: close\r\n\r\n",
        body.len()
    );

    stream
        .write_all(headers.as_bytes())
        .and_then(|_| stream.write_all(&body))
        .map_err(|_| BridgeError::Connection)?;

    let mut reader = BufReader::new(stream);
    let response_head = read_http_head(&mut reader, cancellation)?;

    if !(200..300).contains(&response_head.status_code) {
        let mut error_body = Vec::new();

        read_http_body(
            &mut reader,
            &response_head,
            cancellation,
            MAX_ERROR_BODY_BYTES,
            &mut |bytes| {
                if error_body.len() + bytes.len() > MAX_ERROR_BODY_BYTES {
                    return Err(BridgeError::ResponseTooLarge);
                }

                error_body.extend_from_slice(bytes);
                Ok(())
            },
        )?;

        let payload = serde_json::from_slice::<Value>(&error_body)
            .unwrap_or_else(|_| json!({"message": "Core rejected the request."}));

        on_event(json!({
            "type": "bridge_error",
            "statusCode": response_head.status_code,
            "payload": payload
        }))?;

        return Ok(());
    }

    let content_type = response_head
        .headers
        .get("content-type")
        .map(|value| value.to_ascii_lowercase());

    if !content_type
        .as_deref()
        .is_some_and(|value| value.starts_with("application/x-ndjson"))
    {
        return Err(BridgeError::InvalidResponse);
    }

    let mut terminal_event_seen = false;
    let mut decoder = NdjsonDecoder::default();

    let mut handle_event = |event: Value| {
        let event_type = event
            .get("type")
            .and_then(Value::as_str)
            .ok_or(BridgeError::InvalidResponse)?
            .to_string();

        if terminal_event_seen {
            return Err(BridgeError::InvalidResponse);
        }

        match event_type.as_str() {
            "started" | "delta" => {}
            "completed" | "error" => {
                terminal_event_seen = true;
            }
            _ => return Err(BridgeError::InvalidResponse),
        }

        on_event(event)
    };

    {
        let mut handle_bytes = |bytes: &[u8]| decoder.push(bytes, &mut handle_event);

        read_http_body(
            &mut reader,
            &response_head,
            cancellation,
            MAX_STREAM_RESPONSE_BYTES,
            &mut handle_bytes,
        )?;
    }

    decoder.finish()?;

    if !terminal_event_seen {
        return Err(BridgeError::InvalidResponse);
    }

    Ok(())
}

fn read_http_head<R: Read>(
    reader: &mut R,
    cancellation: &AtomicBool,
) -> Result<HttpResponseHead, BridgeError> {
    let status_line = read_http_line(reader, cancellation)?.ok_or(BridgeError::InvalidResponse)?;

    let status_text =
        std::str::from_utf8(&status_line).map_err(|_| BridgeError::InvalidResponse)?;

    let mut status_parts = status_text.split_whitespace();

    let protocol = status_parts.next().unwrap_or_default();

    if !matches!(protocol, "HTTP/1.0" | "HTTP/1.1") {
        return Err(BridgeError::InvalidResponse);
    }

    let status_code = status_parts
        .next()
        .ok_or(BridgeError::InvalidResponse)?
        .parse::<u16>()
        .map_err(|_| BridgeError::InvalidResponse)?;

    let mut headers = HashMap::new();
    let mut header_bytes = status_line.len() + 2;

    loop {
        let line = read_http_line(reader, cancellation)?.ok_or(BridgeError::InvalidResponse)?;

        header_bytes = header_bytes
            .checked_add(line.len() + 2)
            .ok_or(BridgeError::ResponseTooLarge)?;

        if header_bytes > MAX_HTTP_HEADER_BYTES {
            return Err(BridgeError::ResponseTooLarge);
        }

        if line.is_empty() {
            break;
        }

        let line_text = std::str::from_utf8(&line).map_err(|_| BridgeError::InvalidResponse)?;

        let (name, value) = line_text
            .split_once(':')
            .ok_or(BridgeError::InvalidResponse)?;

        let name = name.trim().to_ascii_lowercase();
        let value = value.trim().to_string();

        if name.is_empty()
            || !name
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
        {
            return Err(BridgeError::InvalidResponse);
        }

        if headers.insert(name, value).is_some() {
            return Err(BridgeError::InvalidResponse);
        }
    }

    let content_length = match headers.get("content-length") {
        Some(value) => Some(
            value
                .parse::<usize>()
                .map_err(|_| BridgeError::InvalidResponse)?,
        ),
        None => None,
    };

    let chunked = match headers.get("transfer-encoding") {
        Some(value) if value.eq_ignore_ascii_case("chunked") => true,
        Some(_) => return Err(BridgeError::InvalidResponse),
        None => false,
    };

    if chunked && content_length.is_some() {
        return Err(BridgeError::InvalidResponse);
    }

    Ok(HttpResponseHead {
        status_code,
        headers,
        content_length,
        chunked,
    })
}

fn read_http_line<R: Read>(
    reader: &mut R,
    cancellation: &AtomicBool,
) -> Result<Option<Vec<u8>>, BridgeError> {
    let mut line = Vec::new();

    loop {
        let mut byte = [0u8; 1];
        let count = read_with_retry(reader, cancellation, &mut byte)?;

        if count == 0 {
            return if line.is_empty() {
                Ok(None)
            } else {
                Err(BridgeError::InvalidResponse)
            };
        }

        if byte[0] == b'\n' {
            if line.last() != Some(&b'\r') {
                return Err(BridgeError::InvalidResponse);
            }

            line.pop();
            return Ok(Some(line));
        }

        line.push(byte[0]);

        if line.len() > MAX_HTTP_LINE_BYTES {
            return Err(BridgeError::ResponseTooLarge);
        }
    }
}

fn read_with_retry<R: Read>(
    reader: &mut R,
    cancellation: &AtomicBool,
    buffer: &mut [u8],
) -> Result<usize, BridgeError> {
    loop {
        if cancellation.load(Ordering::SeqCst) {
            return Err(BridgeError::Cancelled);
        }

        match reader.read(buffer) {
            Ok(count) => return Ok(count),
            Err(error)
                if matches!(
                    error.kind(),
                    std::io::ErrorKind::Interrupted
                        | std::io::ErrorKind::WouldBlock
                        | std::io::ErrorKind::TimedOut
                ) =>
            {
                continue;
            }
            Err(_) => return Err(BridgeError::Connection),
        }
    }
}

fn read_http_body<R: Read, F>(
    reader: &mut R,
    head: &HttpResponseHead,
    cancellation: &AtomicBool,
    max_bytes: usize,
    on_bytes: &mut F,
) -> Result<(), BridgeError>
where
    F: FnMut(&[u8]) -> Result<(), BridgeError>,
{
    let mut total_bytes = 0usize;

    if head.chunked {
        return read_chunked_body(reader, cancellation, max_bytes, &mut total_bytes, on_bytes);
    }

    if let Some(content_length) = head.content_length {
        if content_length > max_bytes {
            return Err(BridgeError::ResponseTooLarge);
        }

        return read_exact_stream(
            reader,
            content_length,
            cancellation,
            max_bytes,
            &mut total_bytes,
            on_bytes,
        );
    }

    let mut buffer = [0u8; 8192];

    loop {
        let count = read_with_retry(reader, cancellation, &mut buffer)?;

        if count == 0 {
            return Ok(());
        }

        process_body_bytes(&buffer[..count], max_bytes, &mut total_bytes, on_bytes)?;
    }
}

fn read_chunked_body<R: Read, F>(
    reader: &mut R,
    cancellation: &AtomicBool,
    max_bytes: usize,
    total_bytes: &mut usize,
    on_bytes: &mut F,
) -> Result<(), BridgeError>
where
    F: FnMut(&[u8]) -> Result<(), BridgeError>,
{
    loop {
        let size_line =
            read_http_line(reader, cancellation)?.ok_or(BridgeError::InvalidResponse)?;

        let size_text =
            std::str::from_utf8(&size_line).map_err(|_| BridgeError::InvalidResponse)?;

        let size_token = size_text
            .split(';')
            .next()
            .ok_or(BridgeError::InvalidResponse)?
            .trim();

        let chunk_size =
            usize::from_str_radix(size_token, 16).map_err(|_| BridgeError::InvalidResponse)?;

        if chunk_size == 0 {
            loop {
                let trailer =
                    read_http_line(reader, cancellation)?.ok_or(BridgeError::InvalidResponse)?;

                if trailer.is_empty() {
                    return Ok(());
                }

                if !trailer.contains(&b':') {
                    return Err(BridgeError::InvalidResponse);
                }
            }
        }

        if chunk_size > max_bytes.saturating_sub(*total_bytes) {
            return Err(BridgeError::ResponseTooLarge);
        }

        read_exact_stream(
            reader,
            chunk_size,
            cancellation,
            max_bytes,
            total_bytes,
            on_bytes,
        )?;

        let mut ending = [0u8; 2];
        read_exact_raw(reader, cancellation, &mut ending)?;

        if ending != *b"\r\n" {
            return Err(BridgeError::InvalidResponse);
        }
    }
}

fn read_exact_stream<R: Read, F>(
    reader: &mut R,
    length: usize,
    cancellation: &AtomicBool,
    max_bytes: usize,
    total_bytes: &mut usize,
    on_bytes: &mut F,
) -> Result<(), BridgeError>
where
    F: FnMut(&[u8]) -> Result<(), BridgeError>,
{
    let mut remaining = length;
    let mut buffer = [0u8; 8192];

    while remaining > 0 {
        let requested = remaining.min(buffer.len());
        let count = read_with_retry(reader, cancellation, &mut buffer[..requested])?;

        if count == 0 {
            return Err(BridgeError::InvalidResponse);
        }

        process_body_bytes(&buffer[..count], max_bytes, total_bytes, on_bytes)?;

        remaining -= count;
    }

    Ok(())
}

fn read_exact_raw<R: Read>(
    reader: &mut R,
    cancellation: &AtomicBool,
    target: &mut [u8],
) -> Result<(), BridgeError> {
    let mut offset = 0;

    while offset < target.len() {
        let count = read_with_retry(reader, cancellation, &mut target[offset..])?;

        if count == 0 {
            return Err(BridgeError::InvalidResponse);
        }

        offset += count;
    }

    Ok(())
}

fn process_body_bytes<F>(
    bytes: &[u8],
    max_bytes: usize,
    total_bytes: &mut usize,
    on_bytes: &mut F,
) -> Result<(), BridgeError>
where
    F: FnMut(&[u8]) -> Result<(), BridgeError>,
{
    *total_bytes = total_bytes
        .checked_add(bytes.len())
        .ok_or(BridgeError::ResponseTooLarge)?;

    if *total_bytes > max_bytes {
        return Err(BridgeError::ResponseTooLarge);
    }

    on_bytes(bytes)
}

#[derive(Default)]
struct NdjsonDecoder {
    pending: Vec<u8>,
}

impl NdjsonDecoder {
    fn push<F>(&mut self, bytes: &[u8], on_event: &mut F) -> Result<(), BridgeError>
    where
        F: FnMut(Value) -> Result<(), BridgeError>,
    {
        for byte in bytes {
            if *byte == b'\n' {
                if self.pending.last() == Some(&b'\r') {
                    self.pending.pop();
                }

                if !self.pending.is_empty() {
                    let event = serde_json::from_slice::<Value>(&self.pending)
                        .map_err(|_| BridgeError::InvalidResponse)?;

                    if !event.is_object() {
                        return Err(BridgeError::InvalidResponse);
                    }

                    on_event(event)?;
                    self.pending.clear();
                }

                continue;
            }

            self.pending.push(*byte);

            if self.pending.len() > MAX_NDJSON_EVENT_BYTES {
                return Err(BridgeError::ResponseTooLarge);
            }
        }

        Ok(())
    }

    fn finish(&self) -> Result<(), BridgeError> {
        if self.pending.is_empty() {
            Ok(())
        } else {
            Err(BridgeError::InvalidResponse)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, Cursor},
        net::TcpListener,
        thread::JoinHandle,
    };

    const TEST_REQUEST_ID: &str = "10000000-0000-4000-8000-000000000001";
    const TEST_CONVERSATION_ID: &str = "20000000-0000-4000-8000-000000000002";

    fn test_request() -> ConversationStreamRequest {
        build_request(
            TEST_REQUEST_ID.to_string(),
            TEST_CONVERSATION_ID.to_string(),
            "Hello from the test.".to_string(),
            "qwen3.5:9b".to_string(),
        )
        .unwrap()
    }

    fn spawn_http_server(response: Vec<u8>) -> (u16, JoinHandle<(String, String, Vec<u8>)>) {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();

        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());

            let mut request_line = String::new();
            reader.read_line(&mut request_line).unwrap();

            let mut headers = String::new();
            let mut content_length = None;

            loop {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();

                if line == "\r\n" || line.is_empty() {
                    break;
                }

                if line.to_ascii_lowercase().starts_with("content-length:") {
                    content_length = line
                        .split_once(':')
                        .map(|(_, value)| value.trim().parse::<usize>().unwrap());
                }

                headers.push_str(&line);
            }

            let mut request_body = vec![0u8; content_length.unwrap_or_default()];
            reader.read_exact(&mut request_body).unwrap();

            for fragment in response.chunks(7) {
                stream.write_all(fragment).unwrap();
            }

            (request_line, headers, request_body)
        });

        (port, handle)
    }

    fn chunked_response(body: &[u8]) -> Vec<u8> {
        let mut response = b"HTTP/1.1 200 OK\r\n\
Content-Type: application/x-ndjson\r\n\
Transfer-Encoding: chunked\r\n\
Connection: close\r\n\r\n"
            .to_vec();

        for fragment in body.chunks(13) {
            response.extend_from_slice(format!("{:X}\r\n", fragment.len()).as_bytes());
            response.extend_from_slice(fragment);
            response.extend_from_slice(b"\r\n");
        }

        response.extend_from_slice(b"0\r\n\r\n");
        response
    }

    #[test]
    fn validates_request_identifiers_and_payload() {
        let request = test_request();

        assert_eq!(request.request_id, TEST_REQUEST_ID);
        assert_eq!(request.conversation_id, TEST_CONVERSATION_ID);
        assert_eq!(request.model, "qwen3.5:9b");
    }

    #[test]
    fn rejects_invalid_request_identifiers() {
        let result = build_request(
            "not-a-uuid".to_string(),
            TEST_CONVERSATION_ID.to_string(),
            "Hello.".to_string(),
            "qwen3.5:9b".to_string(),
        );

        assert!(result.is_err());
    }

    #[test]
    fn rejects_empty_message_content() {
        let result = build_request(
            TEST_REQUEST_ID.to_string(),
            TEST_CONVERSATION_ID.to_string(),
            "   ".to_string(),
            "qwen3.5:9b".to_string(),
        );

        assert!(result.is_err());
    }

    #[test]
    fn rejects_empty_model_name() {
        let result = build_request(
            TEST_REQUEST_ID.to_string(),
            TEST_CONVERSATION_ID.to_string(),
            "Hello.".to_string(),
            "  ".to_string(),
        );

        assert!(result.is_err());
    }

    #[test]
    fn relays_authenticated_chunked_ndjson_stream() {
        let body = format!(
            "{{\"type\":\"started\",\"conversation_id\":\"{}\"}}\n\
     {{\"type\":\"delta\",\"content\":\"Hello\"}}\n\
     {{\"type\":\"completed\",\"message\":{{\"status\":\"completed\"}}}}\n",
            TEST_CONVERSATION_ID
        );

        let response = chunked_response(body.as_bytes());
        let (port, server) = spawn_http_server(response);

        let request = test_request();
        let cancellation = AtomicBool::new(false);
        let mut events = Vec::new();

        relay_core_stream(
            port,
            "test-session-secret",
            &request,
            &cancellation,
            |event| {
                events.push(event);
                Ok(())
            },
        )
        .unwrap();

        let (request_line, headers, request_body) = server.join().unwrap();

        assert_eq!(
            request_line,
            format!(
                "POST /conversations/{}/messages/stream HTTP/1.1\r\n",
                TEST_CONVERSATION_ID
            )
        );

        assert!(headers.contains("X-Kosha-Session: test-session-secret\r\n"));
        assert!(headers.contains("Accept: application/x-ndjson\r\n"));

        let payload: Value = serde_json::from_slice(&request_body).unwrap();

        assert_eq!(payload["content"], "Hello from the test.");
        assert_eq!(payload["model"], "qwen3.5:9b");

        assert_eq!(events.len(), 3);
        assert_eq!(events[0]["type"], "started");
        assert_eq!(events[1]["type"], "delta");
        assert_eq!(events[1]["content"], "Hello");
        assert_eq!(events[2]["type"], "completed");
    }

    #[test]
    fn converts_core_http_errors_into_bridge_events() {
        let body = br#"{"detail":{"code":"conversation_archived"}}"#;

        let mut response = format!(
            "HTTP/1.1 409 Conflict\r\n\
Content-Type: application/json\r\n\
Content-Length: {}\r\n\
Connection: close\r\n\r\n",
            body.len()
        )
        .into_bytes();

        response.extend_from_slice(body);

        let (port, server) = spawn_http_server(response);
        let request = test_request();
        let cancellation = AtomicBool::new(false);
        let mut events = Vec::new();

        relay_core_stream(
            port,
            "test-session-secret",
            &request,
            &cancellation,
            |event| {
                events.push(event);
                Ok(())
            },
        )
        .unwrap();

        server.join().unwrap();

        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["type"], "bridge_error");
        assert_eq!(events[0]["statusCode"], 409);
        assert_eq!(
            events[0]["payload"]["detail"]["code"],
            "conversation_archived"
        );
    }

    #[test]
    fn rejects_conflicting_transfer_encoding_and_content_length() {
        let response = concat!(
            "HTTP/1.1 200 OK\r\n",
            "Content-Type: application/x-ndjson\r\n",
            "Content-Length: 10\r\n",
            "Transfer-Encoding: chunked\r\n",
            "\r\n"
        );

        let mut reader = Cursor::new(response.as_bytes());
        let cancellation = AtomicBool::new(false);

        let result = read_http_head(&mut reader, &cancellation);

        assert_eq!(result.unwrap_err(), BridgeError::InvalidResponse);
    }

    #[test]
    fn rejects_malformed_ndjson_events() {
        let mut decoder = NdjsonDecoder::default();
        let mut events = Vec::new();

        let result = decoder.push(b"{not-json}\n", &mut |event| {
            events.push(event);
            Ok(())
        });

        assert_eq!(result.unwrap_err(), BridgeError::InvalidResponse);
        assert!(events.is_empty());
    }

    #[test]
    fn rejects_incomplete_ndjson_line() {
        let mut decoder = NdjsonDecoder::default();

        decoder
            .push(b"{\"type\":\"started\"}", &mut |_| Ok(()))
            .unwrap();

        assert_eq!(decoder.finish().unwrap_err(), BridgeError::InvalidResponse);
    }
}
