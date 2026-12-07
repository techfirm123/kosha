mod backend;

use tauri::{Manager, RunEvent};

#[tauri::command]
fn core_status(
    state: tauri::State<'_, backend::BackendState>,
) -> backend::CoreStatus {
    state.status()
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .setup(|app| {
            let backend = backend::BackendState::new();

            app.manage(backend.clone());

            backend
                .start_background()
                .map_err(std::io::Error::other)?;

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            core_status
        ])
        .build(tauri::generate_context!())
        .expect("Failed to initialize Kosha");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) =
                app_handle.try_state::<backend::BackendState>()
            {
                state.shutdown();
            }
        }
    });
}