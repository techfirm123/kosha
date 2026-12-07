mod backend;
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
            let instance =
                instance::InstanceContext::initialize(data_dir).map_err(std::io::Error::other)?;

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

            // Start the already-validated Kosha Core supervisor.
            let backend = backend::BackendState::new();

            app.manage(backend.clone());

            backend.start_background().map_err(std::io::Error::other)?;

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![core_status, instance_info])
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
