//! Persistent, versioned personal application configuration.

use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File},
    io::Write,
    path::{Path, PathBuf},
    sync::Mutex,
};
use tempfile::NamedTempFile;

const CONFIGURATION_FILE: &str = "settings.json";
const CONFIGURATION_SCHEMA_VERSION: u32 = 1;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct AppConfiguration {
    pub schema_version: u32,
    pub appearance: AppearanceConfiguration,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct AppearanceConfiguration {
    pub theme: ThemePreference,
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub(super) enum ThemePreference {
    System,
    Dark,
    Light,
}

impl Default for AppConfiguration {
    fn default() -> Self {
        Self {
            schema_version: CONFIGURATION_SCHEMA_VERSION,
            appearance: AppearanceConfiguration::default(),
        }
    }
}

impl Default for AppearanceConfiguration {
    fn default() -> Self {
        Self {
            theme: ThemePreference::Dark,
        }
    }
}

impl AppConfiguration {
    fn validate(&self) -> Result<(), String> {
        if self.schema_version != CONFIGURATION_SCHEMA_VERSION {
            return Err(format!(
                "Unsupported Kosha configuration schema version: {}",
                self.schema_version
            ));
        }

        Ok(())
    }
}

/// Owns the configuration file and its current in-memory representation.
struct ConfigurationStore {
    config_dir: PathBuf,
    configuration: AppConfiguration,
}

/// Thread-safe application state registered with Tauri.
pub(super) struct ConfigurationState(Mutex<ConfigurationStore>);

impl ConfigurationState {
    /// Load the existing configuration or safely create its defaults.
    pub fn initialize(config_dir: PathBuf) -> Result<Self, String> {
        let store = ConfigurationStore::load_or_create(config_dir)?;

        Ok(Self(Mutex::new(store)))
    }

    /// Return the current personal configuration.
    pub fn get(&self) -> Result<AppConfiguration, String> {
        let store = self
            .0
            .lock()
            .map_err(|_| "Kosha configuration lock is unavailable.".to_string())?;

        Ok(store.configuration())
    }

    /// Persist a theme change before updating the in-memory configuration.
    pub fn set_theme(&self, theme: ThemePreference) -> Result<AppConfiguration, String> {
        let mut store = self
            .0
            .lock()
            .map_err(|_| "Kosha configuration lock is unavailable.".to_string())?;

        store.set_theme(theme)
    }
}

impl ConfigurationStore {
    fn load_or_create(config_dir: PathBuf) -> Result<Self, String> {
        fs::create_dir_all(&config_dir)
            .map_err(|error| format!("Cannot create Kosha configuration directory: {error}"))?;

        validate_config_directory(&config_dir)?;
        secure_directory(&config_dir)?;

        let configuration_path = config_dir.join(CONFIGURATION_FILE);

        match fs::symlink_metadata(&configuration_path) {
            Ok(metadata) => {
                validate_configuration_file_type(&metadata)?;
            }

            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                Self::create_default_if_missing(&config_dir, &configuration_path)?;
            }

            Err(error) => {
                return Err(format!("Cannot inspect Kosha configuration file: {error}"));
            }
        }

        let configuration = Self::read_configuration(&configuration_path)?;

        Ok(Self {
            config_dir,
            configuration,
        })
    }

    fn configuration(&self) -> AppConfiguration {
        self.configuration.clone()
    }

    fn set_theme(&mut self, theme: ThemePreference) -> Result<AppConfiguration, String> {
        let mut updated = self.configuration.clone();

        updated.appearance.theme = theme;
        updated.validate()?;

        // Persist first. Only update memory after persistence succeeds.
        self.persist(&updated)?;

        self.configuration = updated.clone();

        Ok(updated)
    }

    fn create_default_if_missing(
        config_dir: &Path,
        configuration_path: &Path,
    ) -> Result<(), String> {
        let configuration = AppConfiguration::default();

        let serialized = serde_json::to_vec_pretty(&configuration)
            .map_err(|error| format!("Cannot serialize default Kosha configuration: {error}"))?;

        let mut temporary = NamedTempFile::new_in(config_dir)
            .map_err(|error| format!("Cannot create temporary configuration file: {error}"))?;

        temporary
            .write_all(&serialized)
            .map_err(|error| format!("Cannot write default Kosha configuration: {error}"))?;

        temporary
            .as_file()
            .sync_all()
            .map_err(|error| format!("Cannot sync default Kosha configuration: {error}"))?;

        secure_file(temporary.path())?;

        // Publish without replacing another process's configuration.
        // The temporary file and destination are on the same filesystem.
        match fs::hard_link(temporary.path(), configuration_path) {
            Ok(()) => {
                sync_directory(config_dir)?;
                Ok(())
            }

            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                // Another application launch created it first.
                Ok(())
            }

            Err(error) => Err(format!("Cannot initialize Kosha configuration: {error}")),
        }
    }

    fn read_configuration(path: &Path) -> Result<AppConfiguration, String> {
        let metadata = fs::symlink_metadata(path)
            .map_err(|error| format!("Cannot inspect Kosha configuration file: {error}"))?;

        validate_configuration_file_type(&metadata)?;

        let contents =
            fs::read(path).map_err(|error| format!("Cannot read Kosha configuration: {error}"))?;

        let configuration: AppConfiguration = serde_json::from_slice(&contents)
            .map_err(|error| format!("Kosha configuration is invalid: {error}"))?;

        configuration.validate()?;
        secure_file(path)?;

        Ok(configuration)
    }

    fn persist(&self, configuration: &AppConfiguration) -> Result<(), String> {
        configuration.validate()?;

        let path = self.config_dir.join(CONFIGURATION_FILE);

        let metadata = fs::symlink_metadata(&path)
            .map_err(|error| format!("Cannot inspect Kosha configuration file: {error}"))?;

        validate_configuration_file_type(&metadata)?;

        let serialized = serde_json::to_vec_pretty(configuration)
            .map_err(|error| format!("Cannot serialize Kosha configuration: {error}"))?;

        let mut temporary = NamedTempFile::new_in(&self.config_dir)
            .map_err(|error| format!("Cannot create temporary configuration file: {error}"))?;

        temporary
            .write_all(&serialized)
            .map_err(|error| format!("Cannot write Kosha configuration: {error}"))?;

        temporary
            .as_file()
            .sync_all()
            .map_err(|error| format!("Cannot sync Kosha configuration: {error}"))?;

        secure_file(temporary.path())?;

        // Atomically replace the existing configuration file.
        // The old file remains intact if writing or syncing the temporary
        // file fails.
        temporary.persist(&path).map_err(|error| {
            format!(
                "Cannot atomically save Kosha configuration: {}",
                error.error
            )
        })?;

        sync_directory(&self.config_dir)?;

        Ok(())
    }
}

fn validate_config_directory(path: &Path) -> Result<(), String> {
    let metadata = fs::symlink_metadata(path)
        .map_err(|error| format!("Cannot inspect Kosha configuration directory: {error}"))?;

    if metadata.file_type().is_symlink() || !metadata.is_dir() {
        return Err("Kosha configuration path must be a regular directory.".to_string());
    }

    Ok(())
}

fn validate_configuration_file_type(metadata: &fs::Metadata) -> Result<(), String> {
    if metadata.file_type().is_symlink() || !metadata.is_file() {
        return Err("Kosha configuration path must refer to a regular file.".to_string());
    }

    Ok(())
}

fn secure_directory(path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;

        fs::set_permissions(path, fs::Permissions::from_mode(0o700))
            .map_err(|error| format!("Cannot secure Kosha configuration directory: {error}"))?;
    }

    #[cfg(not(unix))]
    {
        let _ = path;
    }

    Ok(())
}

fn secure_file(path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;

        fs::set_permissions(path, fs::Permissions::from_mode(0o600))
            .map_err(|error| format!("Cannot secure Kosha configuration file: {error}"))?;
    }

    #[cfg(not(unix))]
    {
        let _ = path;
    }

    Ok(())
}

fn sync_directory(path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        File::open(path)
            .and_then(|directory| directory.sync_all())
            .map_err(|error| format!("Cannot sync Kosha configuration directory: {error}"))?;
    }

    #[cfg(not(unix))]
    {
        let _ = path;
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    #[test]
    fn creates_default_configuration() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        let store = ConfigurationStore::load_or_create(config_dir.clone()).unwrap();

        assert_eq!(
            store.configuration().appearance.theme,
            ThemePreference::Dark
        );

        assert_eq!(
            store.configuration().schema_version,
            CONFIGURATION_SCHEMA_VERSION
        );

        assert!(config_dir.join(CONFIGURATION_FILE).is_file());
    }

    #[test]
    fn restores_configuration_after_restart() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        let first = ConfigurationStore::load_or_create(config_dir.clone()).unwrap();
        let original = first.configuration();

        let second = ConfigurationStore::load_or_create(config_dir).unwrap();

        assert_eq!(second.configuration(), original);
    }

    #[test]
    fn persists_theme_updates() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        let state = ConfigurationState::initialize(config_dir.clone()).unwrap();

        state.set_theme(ThemePreference::Light).unwrap();

        let restored = ConfigurationState::initialize(config_dir).unwrap();

        assert_eq!(
            restored.get().unwrap().appearance.theme,
            ThemePreference::Light
        );
    }

    #[test]
    fn does_not_overwrite_corrupted_configuration() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        let path = config_dir.join(CONFIGURATION_FILE);
        let invalid_contents = b"{ invalid json";

        fs::write(&path, invalid_contents).unwrap();

        let result = ConfigurationStore::load_or_create(config_dir);

        assert!(result.is_err());
        assert_eq!(fs::read(path).unwrap(), invalid_contents);
    }

    #[test]
    fn rejects_unsupported_schema_version() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        let path = config_dir.join(CONFIGURATION_FILE);

        fs::write(
            &path,
            r#"{
                "schemaVersion": 99,
                "appearance": {
                    "theme": "dark"
                }
            }"#,
        )
        .unwrap();

        let result = ConfigurationStore::load_or_create(config_dir);

        assert!(result.is_err());
    }

    #[test]
    fn rejects_unknown_configuration_fields() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        let path = config_dir.join(CONFIGURATION_FILE);

        fs::write(
            &path,
            r#"{
                "schemaVersion": 1,
                "unexpected": true,
                "appearance": {
                    "theme": "dark"
                }
            }"#,
        )
        .unwrap();

        let result = ConfigurationStore::load_or_create(config_dir);

        assert!(result.is_err());
    }

    #[test]
    fn rejects_unknown_theme_values() {
        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        let path = config_dir.join(CONFIGURATION_FILE);

        fs::write(
            &path,
            r#"{
                "schemaVersion": 1,
                "appearance": {
                    "theme": "ultraviolet"
                }
            }"#,
        )
        .unwrap();

        let result = ConfigurationStore::load_or_create(config_dir);

        assert!(result.is_err());
    }

    #[cfg(unix)]
    #[test]
    fn rejects_symbolic_link_configuration_file() {
        use std::os::unix::fs::symlink;

        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        fs::create_dir_all(&config_dir).unwrap();

        let external_file = temporary.path().join("external.json");
        fs::write(&external_file, "{}").unwrap();

        symlink(&external_file, config_dir.join(CONFIGURATION_FILE)).unwrap();

        let result = ConfigurationStore::load_or_create(config_dir);

        assert!(result.is_err());
    }

    #[cfg(unix)]
    #[test]
    fn rejects_symbolic_link_configuration_directory() {
        use std::os::unix::fs::symlink;

        let temporary = tempdir().unwrap();

        let external_dir = temporary.path().join("external");
        fs::create_dir_all(&external_dir).unwrap();

        let config_dir = temporary.path().join("config");
        symlink(&external_dir, &config_dir).unwrap();

        let result = ConfigurationStore::load_or_create(config_dir);

        assert!(result.is_err());
    }

    #[cfg(unix)]
    #[test]
    fn restricts_configuration_permissions() {
        use std::os::unix::fs::PermissionsExt;

        let temporary = tempdir().unwrap();
        let config_dir = temporary.path().join("config");

        ConfigurationStore::load_or_create(config_dir.clone()).unwrap();

        let directory_mode = fs::metadata(&config_dir).unwrap().permissions().mode() & 0o777;

        let file_mode = fs::metadata(config_dir.join(CONFIGURATION_FILE))
            .unwrap()
            .permissions()
            .mode()
            & 0o777;

        assert_eq!(directory_mode, 0o700);
        assert_eq!(file_mode, 0o600);
    }
}
