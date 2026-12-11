mod backend;
mod configuration;
mod conversation_api;
mod conversation_stream;
mod document_api;
mod instance;

use tauri::{Manager, RunEvent};

#[tauri::command]
fn core_status(state: tauri::State<'_, backend::BackendState>) -> backend::CoreStatus {
    state.status()
}

#[tauri::command]
fn get_ai_runtime(
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    state.get_ai_runtime()
}

#[tauri::command]
fn get_ai_models(
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    state.get_ai_models()
}

#[tauri::command]
fn list_conversations(
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    conversation_api::list_conversations(&state)
}

#[tauri::command]
fn create_conversation(
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    conversation_api::create_conversation(&state)
}

#[tauri::command]
fn list_conversation_messages(
    conversation_id: String,
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    conversation_api::list_conversation_messages(&state, &conversation_id)
}

#[tauri::command]
fn rename_conversation(
    conversation_id: String,
    title: String,
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    conversation_api::rename_conversation(&state, &conversation_id, &title)
}

#[tauri::command]
fn start_conversation_stream(
    request_id: String,
    conversation_id: String,
    content: String,
    model: String,
    app_handle: tauri::AppHandle,
    backend: tauri::State<'_, backend::BackendState>,
    streams: tauri::State<'_, conversation_stream::ConversationStreamManager>,
) -> Result<String, String> {
    let (port, session_token) = backend.core_connection()?;

    streams.start(
        app_handle,
        port,
        session_token,
        conversation_stream::ConversationStreamInput {
            request_id,
            conversation_id,
            content,
            model,
        },
    )
}

#[tauri::command]
fn cancel_conversation_stream(
    request_id: String,
    streams: tauri::State<'_, conversation_stream::ConversationStreamManager>,
) -> Result<(), String> {
    streams.cancel(&request_id)
}

#[tauri::command]
fn list_documents(
    state: tauri::State<'_, backend::BackendState>,
) -> Result<backend::CoreApiResponse, String> {
    document_api::list_documents(&state)
}

#[tauri::command]
async fn import_document_from_picker(
    app_handle: tauri::AppHandle,
    state: tauri::State<'_, backend::BackendState>,
) -> Result<Option<backend::CoreApiResponse>, String> {
    document_api::pick_and_import_document(&app_handle, &state)
}

#[tauri::command]
fn instance_info(state: tauri::State<'_, instance::InstanceContext>) -> instance::InstanceInfo {
    state.info()
}

#[tauri::command]
fn get_configuration(
    state: tauri::State<'_, configuration::ConfigurationState>,
) -> Result<configuration::AppConfiguration, String> {
    state.get()
}

#[tauri::command]
fn set_theme(
    theme: configuration::ThemePreference,
    state: tauri::State<'_, configuration::ConfigurationState>,
) -> Result<configuration::AppConfiguration, String> {
    state.set_theme(theme)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let data_dir = app
                .path()
                .app_local_data_dir()
                .map_err(std::io::Error::other)?;

            let instance =
                instance::InstanceContext::initialize(data_dir).map_err(std::io::Error::other)?;

            let info = instance.info();

            eprintln!(
                "[Kosha] Personal instance initialized (id={})",
                info.instance_id
            );

            app.manage(instance);

            let config_dir = app
                .state::<instance::InstanceContext>()
                .data_dir()
                .join("config");

            let configuration = configuration::ConfigurationState::initialize(config_dir)
                .map_err(std::io::Error::other)?;

            app.manage(configuration);

            eprintln!("[Kosha] Personal configuration loaded.");

            app.manage(conversation_stream::ConversationStreamManager::default());

            let database_path = app
                .state::<instance::InstanceContext>()
                .data_dir()
                .join("database")
                .join("kosha.sqlite3");

            let backend = backend::BackendState::new(database_path);

            app.manage(backend.clone());

            backend.start_background().map_err(std::io::Error::other)?;

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            core_status,
            get_ai_runtime,
            get_ai_models,
            list_conversations,
            create_conversation,
            list_conversation_messages,
            rename_conversation,
            start_conversation_stream,
            cancel_conversation_stream,
            list_documents,
            import_document_from_picker,
            instance_info,
            get_configuration,
            set_theme
        ])
        .build(tauri::generate_context!())
        .expect("Failed to initialize Kosha");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(streams) =
                app_handle.try_state::<conversation_stream::ConversationStreamManager>()
            {
                streams.shutdown();
            }

            if let Some(state) = app_handle.try_state::<backend::BackendState>() {
                state.shutdown();
            }
        }
    });
}
