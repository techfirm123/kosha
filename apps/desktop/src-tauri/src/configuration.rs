use serde::{Deserialize, Serialize};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    sync::RwLock,
};
use uuid::Uuid;

const SETTINGS_FILE: &str = "settings.json";
const SETTINGS_SCHEMA_VERSION: u32 = 1;

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum ThemePreference {
    Dark,
    Light,
    System,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct AppearanceConfiguration {
    pub theme: ThemePreference,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct AppConfiguration {
    pub schema_version: u32,
    pub appearance: AppearanceConfiguration,
}

impl Default for AppConfiguration {
    fn default() -> Self {
        Self {
            schema_version: SETTINGS_SCHEMA_VERSION,
            appearance: AppearanceConfiguration {
                theme: ThemePreference::Dark,
            },
        }
    }
}

pub struct ConfigurationState {
    settings_path: PathBuf,
    current: RwLock<AppConfiguration>,
}

impl ConfigurationState {
    /// Load the existing personal configuration or create defaults.
    ///
    /// The settings file is kept inside the installation's config directory.
    pub fn initialize(config_dir: PathBuf) -> Result<Self, String> {
        fs::create_dir_all(&config_dir)
            .map_err(|error| format!("Cannot create Kosha configuration directory: {error}"))?;

        secure_directory(&config_dir)?;

        let settings_path = config_dir.join(SETTINGS_FILE);

        let configuration = match fs::symlink_metadata(&settings_path) {
            Ok(_) => load_configuration(&settings_path)?,

            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                let defaults = AppConfiguration::default();

                match publish_if_missing(&settings_path, &defaults)? {
                    true => defaults,
                    false => load_configuration(&settings_path)?,
                }
            }

            Err(error) => {
                return Err(format!("Cannot inspect Kosha configuration file: {error}"));
            }
        };

        Ok(Self {
            settings_path,
            current: RwLock::new(configuration),
        })
    }

    /// Return the currently loaded configuration.
    pub fn get_configuration(&self) -> Result<AppConfiguration, String> {
        let configuration = self
            .current
            .read()
            .map_err(|_| "Kosha configuration state is unavailable.".to_string())?;

        Ok(configuration.clone())
    }

    /// Persist the selected theme before changing in-memory state.
    pub fn set_theme(&self, theme: ThemePreference) -> Result<AppConfiguration, String> {
        let mut current = self
            .current
            .write()
            .map_err(|_| "Kosha configuration state is unavailable.".to_string())?;

        let updated = AppConfiguration {
            schema_version: SETTINGS_SCHEMA_VERSION,
            appearance: AppearanceConfiguration { theme },
        };

        persist_replacement(&self.settings_path, &updated)?;

        *current = updated.clone();

        Ok(updated)
    }
}

fn load_configuration(path: &Path) -> Result<AppConfiguration, String> {
    let metadata = fs::symlink_metadata(path)
        .map_err(|error| format!("Cannot inspect Kosha settings file: {error}"))?;

    if metadata.file_type().is_symlink() {
        return Err("Kosha settings file must not be a symbolic link.".to_string());
    }

    if !metadata.is_file() {
        return Err("Kosha settings path is not a regular file.".to_string());
    }

    secure_file(path)?;

    let contents =
        fs::read(path).map_err(|error| format!("Cannot read Kosha settings file: {error}"))?;

    let configuration: AppConfiguration = serde_json::from_slice(&contents)
        .map_err(|error| format!("Kosha settings file is invalid: {error}"))?;

    validate_configuration(&configuration)?;

    Ok(configuration)
}

fn validate_configuration(configuration: &AppConfiguration) -> Result<(), String> {
    if configuration.schema_version != SETTINGS_SCHEMA_VERSION {
        return Err(format!(
            "Unsupported Kosha settings schema version: {}",
            configuration.schema_version
        ));
    }

    Ok(())
}

/// Create the default settings file without replacing a file created by
/// another application launch.
fn publish_if_missing(path: &Path, configuration: &AppConfiguration) -> Result<bool, String> {
    let contents = serde_json::to_vec_pretty(configuration)
        .map_err(|error| format!("Cannot serialize Kosha settings: {error}"))?;

    let temporary_path = write_temporary_file(path, &contents)?;

    let publish_result = fs::hard_link(&temporary_path, path);

    let _ = fs::remove_file(&temporary_path);

    match publish_result {
        Ok(()) => {
            sync_parent_directory(path)?;
            Ok(true)
        }

        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Ok(false),

        Err(error) => Err(format!("Cannot publish default Kosha settings: {error}")),
    }
}

/// Atomically replace the settings file on the same filesystem.
///
/// The temporary file is fully written and synced before it becomes the
/// active settings file.
fn persist_replacement(path: &Path, configuration: &AppConfiguration) -> Result<(), String> {
    validate_configuration(configuration)?;

    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.file_type().is_symlink() => {
            return Err("Kosha settings file must not be a symbolic link.".to_string());
        }

        Ok(metadata) if !metadata.is_file() => {
            return Err("Kosha settings path is not a regular file.".to_string());
        }

        Ok(_) => {}

        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return Err("Kosha settings file is missing.".to_string());
        }

        Err(error) => {
            return Err(format!("Cannot inspect Kosha settings file: {error}"));
        }
    }

    let contents = serde_json::to_vec_pretty(configuration)
        .map_err(|error| format!("Cannot serialize Kosha settings: {error}"))?;

    let temporary_path = write_temporary_file(path, &contents)?;

    if let Err(error) = fs::rename(&temporary_path, path) {
        let _ = fs::remove_file(&temporary_path);

        return Err(format!("Cannot persist Kosha settings: {error}"));
    }

    secure_file(path)?;
    sync_parent_directory(path)?;

    Ok(())
}

fn write_temporary_file(path: &Path, contents: &[u8]) -> Result<PathBuf, String> {
    let parent = path
        .parent()
        .ok_or_else(|| "Kosha settings path has no parent directory.".to_string())?;

    let temporary_path = parent.join(format!(".settings-{}.tmp", Uuid::new_v4()));

    let mut options = OpenOptions::new();
    options.write(true).create_new(true);

    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }

    let write_result = (|| -> std::io::Result<()> {
        let mut file = options.open(&temporary_path)?;
        file.write_all(contents)?;
        file.sync_all()?;
        Ok(())
    })();

    if let Err(error) = write_result {
        let _ = fs::remove_file(&temporary_path);

        return Err(format!("Cannot write temporary Kosha settings: {error}"));
    }

    Ok(temporary_path)
}

fn sync_parent_directory(path: &Path) -> Result<(), String> {
    let parent = path
        .parent()
        .ok_or_else(|| "Kosha settings path has no parent directory.".to_string())?;

    let directory = fs::File::open(parent)
        .map_err(|error| format!("Cannot open Kosha config directory: {error}"))?;

    directory
        .sync_all()
        .map_err(|error| format!("Cannot sync Kosha config directory: {error}"))?;

    Ok(())
}

#[cfg(unix)]
fn secure_directory(path: &Path) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;

    fs::set_permissions(path, fs::Permissions::from_mode(0o700))
        .map_err(|error| format!("Cannot secure Kosha configuration directory: {error}"))
}

#[cfg(not(unix))]
fn secure_directory(_path: &Path) -> Result<(), String> {
    Ok(())
}

#[cfg(unix)]
fn secure_file(path: &Path) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;

    fs::set_permissions(path, fs::Permissions::from_mode(0o600))
        .map_err(|error| format!("Cannot secure Kosha settings file: {error}"))
}

#[cfg(not(unix))]
fn secure_file(_path: &Path) -> Result<(), String> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn creates_default_configuration() {
        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        let state = ConfigurationState::initialize(config_dir.clone()).unwrap();

        assert_eq!(
            state.get_configuration().unwrap(),
            AppConfiguration::default()
        );

        assert!(config_dir.join(SETTINGS_FILE).is_file());
    }

    #[test]
    fn persists_theme_across_initialization() {
        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        let first = ConfigurationState::initialize(config_dir.clone()).unwrap();

        first.set_theme(ThemePreference::Light).unwrap();

        let second = ConfigurationState::initialize(config_dir).unwrap();

        assert_eq!(
            second.get_configuration().unwrap().appearance.theme,
            ThemePreference::Light
        );
    }

    #[test]
    fn rejects_unsupported_schema_version() {
        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        fs::write(
            config_dir.join(SETTINGS_FILE),
            r#"{
                "schemaVersion": 99,
                "appearance": {
                    "theme": "dark"
                }
            }"#,
        )
        .unwrap();

        assert!(ConfigurationState::initialize(config_dir).is_err());
    }

    #[test]
    fn rejects_unknown_fields() {
        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        fs::write(
            config_dir.join(SETTINGS_FILE),
            r#"{
                "schemaVersion": 1,
                "unexpected": true,
                "appearance": {
                    "theme": "dark"
                }
            }"#,
        )
        .unwrap();

        assert!(ConfigurationState::initialize(config_dir).is_err());
    }

    #[test]
    fn rejects_invalid_theme_value() {
        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        fs::write(
            config_dir.join(SETTINGS_FILE),
            r#"{
                "schemaVersion": 1,
                "appearance": {
                    "theme": "automatic"
                }
            }"#,
        )
        .unwrap();

        assert!(ConfigurationState::initialize(config_dir).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn secures_configuration_directory_and_file_permissions() {
        use std::os::unix::fs::PermissionsExt;

        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        ConfigurationState::initialize(config_dir.clone()).unwrap();

        let directory_mode = fs::metadata(&config_dir).unwrap().permissions().mode() & 0o777;

        let file_mode = fs::metadata(config_dir.join(SETTINGS_FILE))
            .unwrap()
            .permissions()
            .mode()
            & 0o777;

        assert_eq!(directory_mode, 0o700);
        assert_eq!(file_mode, 0o600);
    }

    #[cfg(unix)]
    #[test]
    fn rejects_symbolic_link_settings_file() {
        use std::os::unix::fs::symlink;

        let temporary = tempfile::tempdir().unwrap();
        let config_dir = temporary.path().join("config");
        fs::create_dir_all(&config_dir).unwrap();

        let target = temporary.path().join("outside.json");
        fs::write(
            &target,
            serde_json::to_vec(&AppConfiguration::default()).unwrap(),
        )
        .unwrap();

        symlink(&target, config_dir.join(SETTINGS_FILE)).unwrap();

        assert!(ConfigurationState::initialize(config_dir).is_err());
    }
}
