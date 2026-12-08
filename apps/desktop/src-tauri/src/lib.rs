mod backend;
mod configuration;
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
        .setup(|app| {
            // Resolve the operating-system-managed local data location.
            let data_dir = app
                .path()
                .app_local_data_dir()
                .map_err(std::io::Error::other)?;

            // Initialize or restore the personal instance first.
            let instance =
                instance::InstanceContext::initialize(data_dir).map_err(std::io::Error::other)?;

            let info = instance.info();

            eprintln!(
                "[Kosha] Personal instance initialized (id={})",
                info.instance_id
            );

            app.manage(instance);

            // Load personal configuration before starting Kosha Core.
            let config_dir = app
                .state::<instance::InstanceContext>()
                .data_dir()
                .join("config");

            let configuration = configuration::ConfigurationState::initialize(config_dir)
                .map_err(std::io::Error::other)?;

            app.manage(configuration);

            eprintln!("[Kosha] Personal configuration loaded.");

            // Keep application data inside this installation's private directory.
            let database_path = app
                .state::<instance::InstanceContext>()
                .data_dir()
                .join("database")
                .join("kosha.sqlite3");

            // Start the managed intelligence engine with its private database path.
            let backend = backend::BackendState::new(database_path);

            app.manage(backend.clone());

            backend.start_background().map_err(std::io::Error::other)?;

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            core_status,
            get_ai_runtime,
            get_ai_models,
            instance_info,
            get_configuration,
            set_theme
        ])
        .build(tauri::generate_context!())
        .expect("Failed to initialize Kosha");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<backend::BackendState>() {
                state.shutdown();
            }
        }
    });
}
