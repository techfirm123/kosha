mod backend;
mod configuration;
mod instance;

use tauri::{Manager, RunEvent};

#[tauri::command]
fn core_status(state: tauri::State<'_, backend::BackendState>) -> backend::CoreStatus {
    state.status()
}

#[tauri::command]
fn instance_info(state: tauri::State<'_, instance::InstanceContext>) -> instance::InstanceInfo {
    state.info()
}

#[tauri::command]
fn get_configuration(
    state: tauri::State<'_, configuration::ConfigurationState>,
) -> Result<configuration::AppConfiguration, String> {
    state.get_configuration()
}

#[tauri::command]
fn set_theme(
    state: tauri::State<'_, configuration::ConfigurationState>,
    theme: configuration::ThemePreference,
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

            // Initialize or restore the personal instance.
            let instance = instance::InstanceContext::initialize(data_dir.clone())
                .map_err(std::io::Error::other)?;

            let info = instance.info();

            eprintln!(
                "[Kosha] Personal instance initialized (id={})",
                info.instance_id
            );

            eprintln!(
                "[Kosha] Instance created with version {}",
                info.created_with_version
            );

            app.manage(instance);

            // Load the installation's private configuration.
            // The instance initializer already creates the config directory.
            let configuration =
                configuration::ConfigurationState::initialize(data_dir.join("config"))
                    .map_err(std::io::Error::other)?;

            app.manage(configuration);

            eprintln!("[Kosha] Personal configuration loaded.");

            // Start the already-validated Kosha Core supervisor.
            let backend = backend::BackendState::new();

            app.manage(backend.clone());

            backend.start_background().map_err(std::io::Error::other)?;

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            core_status,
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
