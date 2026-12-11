use serde::{Deserialize, Serialize};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

const METADATA_FILE: &str = "instance.json";
const METADATA_VERSION: u32 = 1;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub(super) struct InstanceMetadata {
    pub metadata_version: u32,
    pub instance_id: Uuid,
    pub created_at_unix_ms: u64,
    pub created_with_version: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct InstanceInfo {
    pub instance_id: String,
    pub metadata_version: u32,
    pub created_at_unix_ms: u64,
    pub created_with_version: String,
}

pub(super) struct InstanceContext {
    metadata: InstanceMetadata,
    data_dir: PathBuf,
}

impl InstanceContext {
    /// Initialize or restore the existing personal instance.
    pub fn initialize(data_dir: PathBuf) -> Result<Self, String> {
        fs::create_dir_all(&data_dir)
            .map_err(|error| format!("Cannot create Kosha data directory: {error}"))?;

        secure_directory(&data_dir)?;

        let config_dir = data_dir.join("config");

        fs::create_dir_all(&config_dir)
            .map_err(|error| format!("Cannot create Kosha configuration directory: {error}"))?;

        secure_directory(&config_dir)?;

        let metadata_path = data_dir.join(METADATA_FILE);

        let metadata = load_or_create_metadata(&data_dir, &metadata_path)?;

        Ok(Self { metadata, data_dir })
    }

    pub fn data_dir(&self) -> &Path {
        &self.data_dir
    }

    pub fn info(&self) -> InstanceInfo {
        InstanceInfo {
            instance_id: self.metadata.instance_id.to_string(),
            metadata_version: self.metadata.metadata_version,
            created_at_unix_ms: self.metadata.created_at_unix_ms,
            created_with_version: self.metadata.created_with_version.clone(),
        }
    }
}

fn load_or_create_metadata(
    data_dir: &Path,
    metadata_path: &Path,
) -> Result<InstanceMetadata, String> {
    match fs::read(metadata_path) {
        Ok(contents) => {
            let metadata = deserialize_metadata(&contents)?;
            secure_file(metadata_path)?;
            return Ok(metadata);
        }

        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}

        Err(error) => {
            return Err(format!("Cannot read Kosha instance metadata: {error}"));
        }
    }

    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|error| format!("Cannot determine system time: {error}"))?
        .as_millis()
        .try_into()
        .map_err(|_| "Instance timestamp is outside the supported range.")?;

    let metadata = InstanceMetadata {
        metadata_version: METADATA_VERSION,
        instance_id: Uuid::new_v4(),
        created_at_unix_ms: timestamp,
        created_with_version: env!("CARGO_PKG_VERSION").to_string(),
    };

    publish_metadata(data_dir, metadata_path, &metadata)
}

fn publish_metadata(
    data_dir: &Path,
    metadata_path: &Path,
    metadata: &InstanceMetadata,
) -> Result<InstanceMetadata, String> {
    let temporary_path = data_dir.join(format!(".instance-{}.tmp", Uuid::new_v4()));

    let serialized = serde_json::to_vec_pretty(metadata)
        .map_err(|error| format!("Cannot serialize Kosha instance metadata: {error}"))?;

    let mut options = OpenOptions::new();

    options.write(true).create_new(true);

    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }

    let mut file = options
        .open(&temporary_path)
        .map_err(|error| format!("Cannot create temporary instance metadata: {error}"))?;

    let write_result = file.write_all(&serialized).and_then(|()| file.sync_all());

    drop(file);

    if let Err(error) = write_result {
        let _ = fs::remove_file(&temporary_path);

        return Err(format!("Cannot persist Kosha instance metadata: {error}"));
    }

    // Publish the complete file without replacing an existing identity.
    // Hard-link creation is atomic on the supported local filesystems.
    let publish_result = fs::hard_link(&temporary_path, metadata_path);

    let _ = fs::remove_file(&temporary_path);

    match publish_result {
        Ok(()) => {
            secure_file(metadata_path)?;
            Ok(metadata.clone())
        }

        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
            // Another application launch initialized the instance first.
            load_metadata(metadata_path)
        }

        Err(error) => Err(format!("Cannot publish Kosha instance metadata: {error}")),
    }
}

fn load_metadata(path: &Path) -> Result<InstanceMetadata, String> {
    let contents =
        fs::read(path).map_err(|error| format!("Cannot read Kosha instance metadata: {error}"))?;

    let metadata = deserialize_metadata(&contents)?;

    secure_file(path)?;

    Ok(metadata)
}

fn deserialize_metadata(contents: &[u8]) -> Result<InstanceMetadata, String> {
    let metadata: InstanceMetadata = serde_json::from_slice(contents)
        .map_err(|error| format!("Kosha instance metadata is invalid: {error}"))?;

    validate_metadata(&metadata)?;

    Ok(metadata)
}

fn validate_metadata(metadata: &InstanceMetadata) -> Result<(), String> {
    if metadata.metadata_version != METADATA_VERSION {
        return Err(format!(
            "Unsupported Kosha instance metadata version: {}",
            metadata.metadata_version
        ));
    }

    if metadata.instance_id.is_nil() {
        return Err("Kosha instance ID cannot be empty.".to_string());
    }

    if metadata.created_at_unix_ms == 0 {
        return Err("Kosha instance creation timestamp is invalid.".to_string());
    }

    if metadata.created_with_version.trim().is_empty() {
        return Err("Kosha instance creation version is missing.".to_string());
    }

    Ok(())
}

fn secure_directory(path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;

        fs::set_permissions(path, fs::Permissions::from_mode(0o700))
            .map_err(|error| format!("Cannot secure Kosha data directory: {error}"))?;
    }

    Ok(())
}

fn secure_file(path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;

        fs::set_permissions(path, fs::Permissions::from_mode(0o600))
            .map_err(|error| format!("Cannot secure Kosha metadata file: {error}"))?;
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn initializes_new_personal_instance() {
        let temporary = tempdir().unwrap();
        let data_dir = temporary.path().join("kosha");

        let context = InstanceContext::initialize(data_dir.clone()).unwrap();
        let info = context.info();

        assert!(data_dir.join(METADATA_FILE).is_file());
        assert!(data_dir.join("config").is_dir());
        assert!(!Uuid::parse_str(&info.instance_id).unwrap().is_nil());
        assert_eq!(info.metadata_version, METADATA_VERSION);
    }

    #[test]
    fn preserves_identity_across_restarts() {
        let temporary = tempdir().unwrap();
        let data_dir = temporary.path().join("kosha");

        let first = InstanceContext::initialize(data_dir.clone()).unwrap();
        let second = InstanceContext::initialize(data_dir).unwrap();

        let first_info = first.info();
        let second_info = second.info();

        assert_eq!(first_info.instance_id, second_info.instance_id);

        assert_eq!(
            first_info.created_at_unix_ms,
            second_info.created_at_unix_ms
        );
    }

    #[test]
    fn rejects_corrupted_metadata_without_overwriting() {
        let temporary = tempdir().unwrap();
        let data_dir = temporary.path().join("kosha");

        fs::create_dir_all(&data_dir).unwrap();

        let metadata_path = data_dir.join(METADATA_FILE);
        let invalid_contents = b"{ invalid json";

        fs::write(&metadata_path, invalid_contents).unwrap();

        let result = InstanceContext::initialize(data_dir);

        assert!(result.is_err());

        assert_eq!(fs::read(&metadata_path).unwrap(), invalid_contents);
    }

    #[test]
    fn rejects_unsupported_metadata_version() {
        let temporary = tempdir().unwrap();
        let data_dir = temporary.path().join("kosha");

        fs::create_dir_all(&data_dir).unwrap();

        let metadata = InstanceMetadata {
            metadata_version: METADATA_VERSION + 1,
            instance_id: Uuid::new_v4(),
            created_at_unix_ms: 1,
            created_with_version: "0.1.0".to_string(),
        };

        let contents = serde_json::to_vec(&metadata).unwrap();

        fs::write(data_dir.join(METADATA_FILE), &contents).unwrap();

        let result = InstanceContext::initialize(data_dir);

        assert!(result.is_err());
    }

    #[cfg(unix)]
    #[test]
    fn restricts_instance_directory_and_metadata_permissions() {
        use std::os::unix::fs::PermissionsExt;

        let temporary = tempdir().unwrap();
        let data_dir = temporary.path().join("kosha");

        InstanceContext::initialize(data_dir.clone()).unwrap();

        let directory_mode = fs::metadata(&data_dir).unwrap().permissions().mode() & 0o777;

        let file_mode = fs::metadata(data_dir.join(METADATA_FILE))
            .unwrap()
            .permissions()
            .mode()
            & 0o777;

        assert_eq!(directory_mode, 0o700);
        assert_eq!(file_mode, 0o600);
    }
}
