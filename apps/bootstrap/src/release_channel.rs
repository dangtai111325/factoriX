//! Signed release-channel verification and update planning (read-only for installations).
//!
//! All TUF metadata parsing, canonicalization, signature/threshold verification,
//! expiry enforcement, consistent-snapshot handling and anti-rollback state are
//! delegated to the maintained `tough` crate. This module adds the FactoriX
//! channel policy (staging/internal only, `linux/amd64`, strict pointer/release
//! schema), local/HTTPS transport, owner-only atomic rollback state and bounded
//! artifact staging into an explicit directory. It never installs, applies,
//! restarts or deploys anything.

use crate::docker::Docker;
use crate::host;
use anyhow::{anyhow, bail, ensure, Context, Result};
use fs2::FileExt;
use futures_util::StreamExt;
use regex::Regex;
use semver::Version;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::collections::{BTreeSet, HashSet};
use std::fmt;
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Duration;
use tough::{
    Bytes, ExpirationEnforcement, IntoVec, Limits, Repository, RepositoryLoader, TargetName,
    Transport, TransportError, TransportErrorKind, TransportStream,
};
use url::{Host, Url};
use uuid::Uuid;

pub(crate) const MAX_METADATA_BYTES: usize = 256 * 1024;
const MAX_STATE_FILE_BYTES: usize = 2 * 1024 * 1024;
const MAX_ARTIFACT_BYTES: u64 = 32 * 1024 * 1024 * 1024;
const MAX_SEQUENCE: u64 = 2_147_483_647;
const MAX_CONFIG_SCHEMA: u64 = 1_000_000;
const MAX_REMOTE_MANIFEST_BYTES: u64 = 4 * 1024 * 1024;
const REMOTE_REPOSITORY_STAGING: &str = "ghcr.io/dangtai111325/factorix-appliance-staging";
const REMOTE_REPOSITORY_INTERNAL: &str = "ghcr.io/dangtai111325/factorix-appliance";
const PRODUCT: &str = "factorix";
const PLATFORM_LINUX_AMD64: &str = "linux/amd64";
const STATE_LOCK_FILE: &str = ".update.lock";
const EMBEDDED_PUBLIC_ROOT: &[u8] = include_bytes!("ota-trust-root.json");

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RootSource {
    CallerFile(PathBuf),
    Embedded,
}

impl RootSource {
    pub fn label(&self) -> &'static str {
        match self {
            Self::CallerFile(_) => "caller_file",
            Self::Embedded => "embedded_build",
        }
    }
}

impl From<PathBuf> for RootSource {
    fn from(path: PathBuf) -> Self {
        Self::CallerFile(path)
    }
}


#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Channel {
    Staging,
    Internal,
}

impl Channel {
    #[cfg_attr(not(test), allow(dead_code))]
    pub fn parse(value: &str) -> Result<Self> {
        match value {
            "staging" => Ok(Self::Staging),
            "internal" => Ok(Self::Internal),
            "stable" => bail!("Stable channel is not allowed in this beta slice"),
            other => bail!("Unsupported channel: {other}"),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Staging => "staging",
            Self::Internal => "internal",
        }
    }
}

#[derive(Debug, Clone)]
pub struct UpdateCheckOptions {
    pub channel: Channel,
    pub repository: String,
    pub root: RootSource,
    pub state_dir: PathBuf,
    pub artifact_out: Option<PathBuf>,
    pub stage_image: bool,
    pub installed_version: Option<String>,
    pub current_channel: Option<Channel>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct Artifact {
    name: String,
    length: u64,
    sha256: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct Oci {
    reference: String,
    manifest_digest: String,
    config_identity: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct RemoteOci {
    repository: String,
    platform: String,
    manifest_digest: String,
    config_identity: String,
    manifest_length: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct Compatibility {
    minimum_agent: String,
    minimum_config_schema: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct PackageProvenance {
    pub schema_version: u64,
    pub artifact_sha256: String,
    pub release_metadata_sha256: String,
    pub manifest_sha256: String,
    pub package_fingerprint: String,
    pub compose_sha256: String,
}

/// Typed signed source facts for verifying an installed online build. This is
/// not local enrollment, freshness across updates, or apply authorization.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct VerifiedInstallationSource {
    pub(crate) version: String,
    pub(crate) source_commit: String,
    pub(crate) local_image_reference: String,
    pub(crate) local_manifest_digest: String,
    pub(crate) local_config_identity: String,
    pub(crate) package_provenance: PackageProvenance,
    pub(crate) root_source: &'static str,
    pub(crate) artifact_name: String,
    pub(crate) artifact_length: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct ReleaseMetadata {
    schema_version: u64,
    product: String,
    version: String,
    source_commit: String,
    platform: String,
    artifact: Artifact,
    oci: Oci,
    #[serde(skip_serializing_if = "Option::is_none")]
    remote_oci: Option<RemoteOci>,
    compatibility: Compatibility,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum PointerAction {
    Publish,
    Promote,
    Withdraw,
}

impl PointerAction {
    fn as_str(self) -> &'static str {
        match self {
            Self::Publish => "publish",
            Self::Promote => "promote",
            Self::Withdraw => "withdraw",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
struct ChannelPointer {
    schema_version: u64,
    product: String,
    channel: String,
    action: PointerAction,
    sequence: u64,
    version: Option<String>,
    platform: Option<String>,
    source_commit: Option<String>,
    artifact: Option<Artifact>,
    oci: Option<Oci>,
    compatibility: Option<Compatibility>,
    release_target: Option<String>,
    release_metadata_sha256: Option<String>,
    withdrawn_version: Option<String>,
}

pub fn run_update_check(options: UpdateCheckOptions) -> Result<Value> {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .context("Could not start update verification runtime")?;
    runtime.block_on(check_update_async(options))
}

fn validate_stage_options(options: &UpdateCheckOptions) -> Result<()> {
    if !options.stage_image {
        return Ok(());
    }
    ensure!(
        options.artifact_out.is_none(),
        "--stage-image cannot be combined with --artifact-out"
    );
    ensure!(
        options.installed_version.is_some(),
        "--stage-image requires --installed-version for the forward comparison"
    );
    if let Some(current) = options.current_channel {
        ensure!(
            current == options.channel,
            "--current-channel must match --channel when staging an image"
        );
    }
    Ok(())
}

fn inspect_staged_image(
    docker: &Docker,
    release: &ReleaseMetadata,
    remote: &RemoteOci,
    reference: &str,
) -> Result<Option<String>> {
    let Some(image) = docker.inspect_image(reference)? else {
        return Ok(None);
    };
    ensure!(
        image["Os"] == "linux" && image["Architecture"] == "amd64",
        "Staged image is not linux/amd64"
    );
    ensure!(
        image["RepoDigests"].as_array().is_some_and(|items| {
            items.iter().any(|item| item.as_str() == Some(reference))
        }),
        "Staged image does not report the exact signed repository digest"
    );
    let id = image["Id"].as_str().unwrap_or_default();
    ensure!(
        id == remote.manifest_digest || id == remote.config_identity,
        "Staged image identity does not match signed remote OCI metadata"
    );
    let labels = image["Config"]["Labels"]
        .as_object()
        .context("Staged image has no configuration labels")?;
    let label = |name: &str| labels.get(name).and_then(Value::as_str);
    ensure!(
        label("com.factorix.product") == Some("FactoriX")
            && label("org.opencontainers.image.version") == Some(release.version.as_str())
            && label("org.opencontainers.image.revision") == Some(release.source_commit.as_str()),
        "Staged image labels do not match signed release metadata"
    );
    Ok(Some(id.to_owned()))
}

fn stage_remote_image(
    docker: &Docker,
    release: &ReleaseMetadata,
    remote: &RemoteOci,
) -> Result<Value> {
    ensure!(
        remote.platform == PLATFORM_LINUX_AMD64
            && remote.config_identity == release.oci.config_identity
            && release.platform == PLATFORM_LINUX_AMD64,
        "Signed remote OCI metadata is inconsistent"
    );
    let reference = format!("{}@{}", remote.repository, remote.manifest_digest);
    docker.check_identity()?;
    let mut id = inspect_staged_image(docker, release, remote, &reference)?;
    let mut pulled = false;
    if id.is_none() {
        docker.check_identity()?;
        docker
            .run(
                &["image", "pull", "--platform", "linux/amd64", &reference],
                None,
                1800,
            )
            .context("Could not download the signed application image for staging")?;
        pulled = true;
        docker.check_identity()?;
        id = inspect_staged_image(docker, release, remote, &reference)?;
    }
    docker.check_identity()?;
    let engine_id = id.context("Signed application image was not present after pull")?;
    Ok(json!({
        "reference": reference,
        "engine_id": engine_id,
        "pulled": pulled,
    }))
}

async fn check_update_async(options: UpdateCheckOptions) -> Result<Value> {
    check_update_with_docker(options, Docker::local).await
}

async fn check_update_with_docker<F>(options: UpdateCheckOptions, open_docker: F) -> Result<Value>
where
    F: FnOnce() -> Result<Docker>,
{
    check_update_internal(options, open_docker)
        .await
        .map(|(result, _)| result)
}

pub(crate) fn verify_installation_source(
    channel: Channel,
    repository: &Path,
    root: impl Into<RootSource>,
) -> Result<VerifiedInstallationSource> {
    ensure!(
        repository.is_dir(),
        "Source verification requires an existing local metadata directory, not a URL"
    );
    let local = absolute_path(repository)?;
    let local = local
        .to_str()
        .context("Local metadata repository path must be valid UTF-8")?;
    ensure!(
        !local.contains("://"),
        "Source verification requires a local metadata directory, not a URL"
    );
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .context("Could not start source verification runtime")?;
    runtime.block_on(async {
        let state = tempfile::tempdir().context("Could not create private verification state")?;
        let options = UpdateCheckOptions {
            channel,
            repository: local.to_owned(),
            root: root.into(),
            state_dir: state.path().join("state"),
            artifact_out: None,
            stage_image: false,
            installed_version: None,
            current_channel: None,
        };
        let (_, source) = check_update_internal(options, || -> Result<Docker> {
            bail!("Source metadata verification must not open Docker")
        })
        .await?;
        source.context("Signed channel has no active schema 2 release with package provenance")
    })
}

fn check_media_metadata(metadata: &fs::Metadata, expected_length: u64, label: &str) -> Result<()> {
    ensure!(!metadata.file_type().is_symlink(), "{label} must not be a symbolic link");
    ensure!(metadata.is_file(), "{label} is not a regular file");
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        ensure!(
            metadata.file_attributes() & 0x400 == 0,
            "{label} must not be a reparse point"
        );
    }
    ensure!(
        metadata.len() == expected_length,
        "Installer media length does not match signed artifact"
    );
    Ok(())
}

fn verify_media_file_exact(path: &Path, expected_length: u64, expected_sha256: &str) -> Result<()> {
    ensure!(
        expected_length > 0 && expected_length <= MAX_ARTIFACT_BYTES,
        "Signed installer media length is invalid or exceeds its bound"
    );
    ensure!(
        is_lowercase_hex(expected_sha256, 64),
        "Signed installer media digest is invalid"
    );
    let absolute = absolute_path(path)?;
    reject_symlink_components(&absolute)?;
    let before = fs::symlink_metadata(&absolute).context("Unable to inspect local installer media")?;
    check_media_metadata(&before, expected_length, "Installer media")?;
    #[cfg(unix)]
    let before_identity = {
        use std::os::unix::fs::MetadataExt;
        (before.dev(), before.ino())
    };
    let mut file = fs::File::open(&absolute).context("Unable to open local installer media")?;
    let opened = file.metadata().context("Unable to inspect opened installer media")?;
    check_media_metadata(&opened, expected_length, "Installer media")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        ensure!(
            (opened.dev(), opened.ino()) == before_identity,
            "Local installer media changed while opening"
        );
    }
    let limit = expected_length
        .checked_add(1)
        .context("Signed installer media length is invalid or exceeds its bound")?;
    let mut reader = (&mut file).take(limit);
    let mut buffer = vec![0u8; 1024 * 1024];
    let mut hasher = Sha256::new();
    let mut total: u64 = 0;
    loop {
        let read = reader
            .read(&mut buffer)
            .context("Unable to read local installer media")?;
        if read == 0 {
            break;
        }
        total = total
            .checked_add(read as u64)
            .context("Installer media length does not match signed artifact")?;
        ensure!(
            total <= expected_length,
            "Installer media length does not match signed artifact"
        );
        hasher.update(&buffer[..read]);
    }
    ensure!(
        total == expected_length,
        "Installer media length does not match signed artifact"
    );
    let after_handle = file.metadata().context("Unable to verify installer media handle")?;
    check_media_metadata(&after_handle, expected_length, "Installer media")?;
    reject_symlink_components(&absolute)?;
    let after_path = fs::symlink_metadata(&absolute).context("Unable to re-inspect local installer media")?;
    check_media_metadata(&after_path, expected_length, "Installer media")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let after_identity = (after_path.dev(), after_path.ino());
        ensure!(
            after_identity == before_identity
                && (after_handle.dev(), after_handle.ino()) == before_identity,
            "Local installer media changed while reading"
        );
    }
    let actual_sha256 = hex::encode(hasher.finalize());
    ensure!(
        actual_sha256 == expected_sha256,
        "Installer media SHA-256 does not match signed artifact"
    );
    Ok(())
}

/// Verify a local installer ZIP's exact signed length/SHA-256 against the embedded build root only.
/// This is an advisory read-only byte check, not enrollment, extraction or apply authorization.
pub(crate) fn verify_installation_media(
    channel: Channel,
    repository: &Path,
    zip: &Path,
) -> Result<Value> {
    let source = verify_installation_source(channel, repository, RootSource::Embedded)?;
    ensure!(
        source.root_source == RootSource::Embedded.label(),
        "Installer media verification requires the embedded public root"
    );
    verify_media_file_exact(
        zip,
        source.artifact_length,
        &source.package_provenance.artifact_sha256,
    )?;
    Ok(json!({
        "zip_sha256": source.package_provenance.artifact_sha256,
        "zip_length": source.artifact_length,
        "signed_artifact_name": source.artifact_name,
        "release_version": source.version,
        "source_commit": source.source_commit,
        "channel": channel.as_str(),
        "root_source": source.root_source,
        "zip_bytes_verified": true,
        "apply_authorized": false,
        "enrollment_created": false,
    }))
}

async fn check_update_internal<F>(
    options: UpdateCheckOptions,
    open_docker: F,
) -> Result<(Value, Option<VerifiedInstallationSource>)>
where
    F: FnOnce() -> Result<Docker>,
{
    validate_stage_options(&options)?;
    if let Some(installed) = options.installed_version.as_deref() {
        parse_strict_version(installed, "installed_version")?;
    }
    let root_bytes = resolve_root_source(&options.root)?;
    let state_dir = ensure_private_dir(&options.state_dir)?;
    let _state_lock = lock_state_dir(&state_dir)?;
    let location = RepositoryLocation::parse(&options.repository, options.channel)?;
    let transport = FactorixTransport::new(&location)?;
    let (work, previous_state_files) = prepare_work_datastore(&state_dir)?;

    let repository = RepositoryLoader::new(
        &root_bytes,
        location.metadata_base.clone(),
        location.targets_base.clone(),
    )
    .transport(transport)
    .limits(Limits {
        max_root_size: MAX_METADATA_BYTES as u64,
        max_timestamp_size: MAX_METADATA_BYTES as u64,
        max_snapshot_size: MAX_METADATA_BYTES as u64,
        max_targets_size: MAX_STATE_FILE_BYTES as u64,
        max_root_updates: 32,
    })
    .datastore(&work.path)
    .expiration_enforcement(ExpirationEnforcement::Safe)
    .load()
    .await
    .context("TUF metadata verification failed")?;

    ensure!(
        repository.root().signed.consistent_snapshot,
        "TUF repository must use consistent snapshots"
    );

    let metadata_versions = json!({
        "root": repository.root().signed.version.get(),
        "targets": repository.targets().signed.version.get(),
        "snapshot": repository.snapshot().signed.version.get(),
        "timestamp": repository.timestamp().signed.version.get(),
    });
    let root_version = repository.root().signed.version.get();
    let targets_version = repository.targets().signed.version.get();
    let snapshot_version = repository.snapshot().signed.version.get();
    let timestamp_version = repository.timestamp().signed.version.get();

    let pointer_target_path = format!("channels/{}/current.json", options.channel.as_str());
    let pointer_bytes =
        read_metadata_target(&repository, &pointer_target_path, "channel pointer").await?;
    let pointer_value = parse_json_strict(&pointer_bytes, MAX_METADATA_BYTES, "channel pointer")?;
    let pointer = validate_pointer_value(&pointer_value, options.channel.as_str())?;

    let (mut result, verified_source) = match pointer.action {
        PointerAction::Withdraw => {
            commit_datastore(&state_dir, &work.path, &previous_state_files)?;
            if options.stage_image {
                bail!("Channel is withdrawn; no active image to stage");
            }
            let withdrawn_version = pointer
                .withdrawn_version
                .clone()
                .context("Withdraw pointer is missing withdrawn_version")?;
            let withdrawn_field = pointer.withdrawn_version.clone();
            (json!({
                "verified": true,
                "metadata_verified": true,
                "fresh": true,
                "channel": options.channel.as_str(),
                "action": pointer.action.as_str(),
                "sequence": pointer.sequence,
                "version": withdrawn_version,
                "withdrawn_version": withdrawn_field,
                "pointer_target": pointer_target_path,
                "pointer": pointer,
                "metadata_versions": metadata_versions,
                "root_version": root_version,
                "targets_version": targets_version,
                "snapshot_version": snapshot_version,
                "timestamp_version": timestamp_version,
                "update_available": false,
                "version_relation": Value::Null,
                "apply_authorized": false,
                "installed_version": options.installed_version,
                "current_channel": options.current_channel.map(Channel::as_str),
                "platform": Value::Null,
                "source_commit": Value::Null,
                "artifact": Value::Null,
                "oci": Value::Null,
                "remote_oci": Value::Null,
                "compatibility": Value::Null,
                "release_target": Value::Null,
                "artifact_target": Value::Null,
                "release_metadata_sha256": Value::Null,
                "package_provenance": Value::Null,
                "package_provenance_verified": false,
                "artifact_verified": false,
                "release": Value::Null,
            }), None)
        }
        PointerAction::Publish | PointerAction::Promote => {
            let version = pointer.version.clone().context("Pointer is missing version")?;
            let platform = pointer
                .platform
                .clone()
                .context("Pointer is missing platform")?;
            ensure!(
                platform == PLATFORM_LINUX_AMD64,
                "Unsupported platform"
            );
            let source_commit = pointer
                .source_commit
                .clone()
                .context("Pointer is missing source_commit")?;
            let expected_release_target = release_target_path(&version, &platform)?;
            ensure!(
                pointer.release_target.as_deref() == Some(expected_release_target.as_str()),
                "Channel pointer references an unexpected release metadata path"
            );
            let release_bytes =
                read_metadata_target(&repository, &expected_release_target, "release metadata")
                    .await?;
            let release_value =
                parse_json_strict(&release_bytes, MAX_METADATA_BYTES, "release metadata")?;
            let release = validate_release_metadata_value(
                &release_value,
                Some(version.as_str()),
                Some(PLATFORM_LINUX_AMD64),
                Some(source_commit.as_str()),
            )?;
            ensure_remote_oci_for_channel(&release, options.channel)?;
            let release_metadata_sha256 = sha256_hex(&release_bytes);
            ensure!(
                pointer.artifact.as_ref() == Some(&release.artifact)
                    && pointer.oci.as_ref() == Some(&release.oci)
                    && pointer.compatibility.as_ref() == Some(&release.compatibility)
                    && pointer.release_metadata_sha256.as_deref()
                        == Some(release_metadata_sha256.as_str()),
                "Channel pointer does not match its bound release metadata"
            );

            let artifact_target_path = artifact_target_path(
                &release.version,
                &release.platform,
                &release.artifact.name,
            )?;
            let artifact_target_name = TargetName::new(artifact_target_path.clone())
                .map_err(|error| anyhow!("Invalid artifact target path: {error}"))?;
            let artifact_target = repository
                .targets()
                .signed
                .targets
                .get(&artifact_target_name)
                .ok_or_else(|| anyhow!("Channel pointer references missing artifact target"))?;
            let target_sha: &[u8] = &artifact_target.hashes.sha256;
            ensure!(
                target_sha.len() == 32
                    && hex::encode(target_sha) == release.artifact.sha256,
                "Artifact target does not match release metadata"
            );
            ensure!(
                artifact_target.length == release.artifact.length,
                "Artifact target does not match release metadata"
            );
            let provenance_path =
                package_provenance_target_path(&release.version, &release.platform)?;
            let package_provenance = read_package_provenance(
                &repository,
                &provenance_path,
                &release,
                &release_metadata_sha256,
            )
            .await?;
            let package_provenance_verified = package_provenance.is_some();

            // Persist verified TUF metadata/rollback state only after metadata and
            // signed release bindings have been validated.
            commit_datastore(&state_dir, &work.path, &previous_state_files)?;

            let version_relation = match options.installed_version.as_deref() {
                None => "unknown",
                Some(installed) => {
                    let installed = parse_strict_version(installed, "installed_version")?;
                    let target = parse_strict_version(&version, "version")?;
                    match target.cmp(&installed) {
                        Ordering::Greater => "newer",
                        Ordering::Equal => "same",
                        Ordering::Less => "older",
                    }
                }
            };
            let update_available = version_relation == "newer";
            let verified_source = if release.remote_oci.is_some() {
                package_provenance.as_ref().map(|provenance| VerifiedInstallationSource {
                    version: release.version.clone(),
                    source_commit: release.source_commit.clone(),
                    local_image_reference: release.oci.reference.clone(),
                    local_manifest_digest: release.oci.manifest_digest.clone(),
                    local_config_identity: release.oci.config_identity.clone(),
                    package_provenance: provenance.clone(),
                    root_source: options.root.label(),
                    artifact_name: release.artifact.name.clone(),
                    artifact_length: release.artifact.length,
                })
            } else {
                None
            };
            let mut staged_image = None;
            if options.stage_image {
                ensure!(
                    version_relation == "newer",
                    "Image staging requires a strictly newer signed release"
                );
                let remote = release
                    .remote_oci
                    .as_ref()
                    .context("Image staging requires signed remote OCI metadata (release schema 2)")?;
                ensure!(
                    package_provenance.is_some(),
                    "Image staging requires verified signed package provenance"
                );
                let docker = open_docker()?;
                staged_image = Some(stage_remote_image(&docker, &release, remote)?);
            }
            let release_json = serde_json::to_value(&release)?;

            let mut result = json!({
                "verified": true,
                "metadata_verified": true,
                "fresh": true,
                "channel": options.channel.as_str(),
                "action": pointer.action.as_str(),
                "sequence": pointer.sequence,
                "version": version,
                "withdrawn_version": Value::Null,
                "pointer_target": pointer_target_path,
                "pointer": pointer,
                "metadata_versions": metadata_versions,
                "root_version": root_version,
                "targets_version": targets_version,
                "snapshot_version": snapshot_version,
                "timestamp_version": timestamp_version,
                "update_available": update_available,
                "version_relation": version_relation,
                "apply_authorized": false,
                "installed_version": options.installed_version,
                "current_channel": options.current_channel.map(Channel::as_str),
                "platform": release.platform.clone(),
                "source_commit": release.source_commit.clone(),
                "artifact": release.artifact.clone(),
                "oci": release.oci.clone(),
                "remote_oci": release.remote_oci.clone(),
                "compatibility": release.compatibility.clone(),
                "release_target": expected_release_target,
                "artifact_target": artifact_target_path,
                "release_metadata_sha256": pointer.release_metadata_sha256.clone(),
                "package_provenance": package_provenance,
                "package_provenance_verified": package_provenance_verified,
                "artifact_verified": false,
                "release": release_json,
            });
            if let Some(staged) = staged_image {
                result["remote_image_staged"] = json!(true);
                result["staged_image"] = staged;
            }
            (result, verified_source)
        }
    };

    if let Some(artifact_dir) = options.artifact_out.as_deref() {
        let action = result["action"].as_str().unwrap_or_default();
        ensure!(
            action != "withdraw",
            "Channel is withdrawn; no active artifact"
        );
        let release: ReleaseMetadata = serde_json::from_value(result["release"].clone())
            .context("Validated release metadata could not be reconstructed")?;
        let artifact_target_path = result["artifact_target"]
            .as_str()
            .context("Validated artifact target path is missing")?
            .to_owned();
        let staged = download_artifact(
            &repository,
            &artifact_target_path,
            &release.artifact,
            artifact_dir,
        )
        .await?;
        result["artifact_verified"] = json!(true);
        result["staged_artifact"] = json!(staged.to_string_lossy());
    }
    Ok((result, verified_source))
}

fn validate_package_provenance_value(
    value: &Value,
    expected_artifact_sha256: &str,
    expected_release_metadata_sha256: &str,
) -> Result<PackageProvenance> {
    ensure!(
        sha256_regex().is_match(expected_artifact_sha256),
        "Invalid expected artifact digest"
    );
    ensure!(
        sha256_regex().is_match(expected_release_metadata_sha256),
        "Invalid expected release metadata digest"
    );
    let object = expect_object(
        value,
        &[
            "schema_version",
            "artifact_sha256",
            "release_metadata_sha256",
            "manifest_sha256",
            "package_fingerprint",
            "compose_sha256",
        ],
        "package provenance",
    )?;
    let schema_version = expect_int(
        object.get("schema_version").expect("validated field"),
        "schema_version",
        1,
        1,
    )?;
    let artifact_sha256 = expect_str(
        object.get("artifact_sha256").expect("validated field"),
        "artifact_sha256",
        64,
        Some(sha256_regex()),
    )?;
    let release_metadata_sha256 = expect_str(
        object.get("release_metadata_sha256").expect("validated field"),
        "release_metadata_sha256",
        64,
        Some(sha256_regex()),
    )?;
    let manifest_sha256 = expect_str(
        object.get("manifest_sha256").expect("validated field"),
        "manifest_sha256",
        64,
        Some(sha256_regex()),
    )?;
    let package_fingerprint = expect_str(
        object.get("package_fingerprint").expect("validated field"),
        "package_fingerprint",
        64,
        Some(sha256_regex()),
    )?;
    let compose_sha256 = expect_str(
        object.get("compose_sha256").expect("validated field"),
        "compose_sha256",
        64,
        Some(sha256_regex()),
    )?;
    ensure!(
        artifact_sha256 == expected_artifact_sha256,
        "Package provenance artifact digest does not match release metadata"
    );
    ensure!(
        release_metadata_sha256 == expected_release_metadata_sha256,
        "Package provenance release metadata digest does not match signed release metadata"
    );
    Ok(PackageProvenance {
        schema_version,
        artifact_sha256,
        release_metadata_sha256,
        manifest_sha256,
        package_fingerprint,
        compose_sha256,
    })
}

async fn read_package_provenance(
    repository: &Repository,
    target_path: &str,
    release: &ReleaseMetadata,
    release_metadata_sha256: &str,
) -> Result<Option<PackageProvenance>> {
    let target_name = TargetName::new(target_path)
        .map_err(|error| anyhow!("Invalid package provenance target path: {error}"))?;
    if !repository.targets().signed.targets.contains_key(&target_name) {
        return Ok(None);
    }
    let data = read_metadata_target(repository, target_path, "package provenance").await?;
    let value = parse_json_strict(&data, MAX_METADATA_BYTES, "package provenance")?;
    let provenance = validate_package_provenance_value(
        &value,
        &release.artifact.sha256,
        release_metadata_sha256,
    )?;
    Ok(Some(provenance))
}

async fn read_metadata_target(
    repository: &Repository,
    target_path: &str,
    label: &str,
) -> Result<Vec<u8>> {
    let target_name = TargetName::new(target_path)
        .map_err(|error| anyhow!("Invalid {label} target path: {error}"))?;
    let target = repository
        .targets()
        .signed
        .targets
        .get(&target_name)
        .ok_or_else(|| anyhow!("{label} target is missing from signed targets metadata"))?;
    ensure!(
        target.length > 0 && target.length <= MAX_METADATA_BYTES as u64,
        "{label} target is empty or exceeds its size bound"
    );
    let target_sha: &[u8] = &target.hashes.sha256;
    ensure!(
        target_sha.len() == 32,
        "{label} target does not carry a SHA-256 digest"
    );
    let stream = repository
        .read_target(&target_name)
        .await
        .with_context(|| format!("Failed to read {label} target"))?
        .ok_or_else(|| anyhow!("{label} target is missing from signed targets metadata"))?;
    let data = stream
        .into_vec()
        .await
        .with_context(|| format!("Failed to verify {label} target"))?;
    ensure!(
        !data.is_empty() && data.len() as u64 == target.length,
        "{label} target length mismatch"
    );
    ensure!(
        sha256_hex(&data) == hex::encode(target_sha),
        "{label} target SHA-256 mismatch"
    );
    Ok(data)
}

async fn download_artifact(
    repository: &Repository,
    target_path: &str,
    expected: &Artifact,
    artifact_dir: &Path,
) -> Result<PathBuf> {
    let target_name = TargetName::new(target_path)
        .map_err(|error| anyhow!("Invalid artifact target path: {error}"))?;
    let target = repository
        .targets()
        .signed
        .targets
        .get(&target_name)
        .ok_or_else(|| anyhow!("Channel pointer references missing artifact target"))?;
    let target_sha: &[u8] = &target.hashes.sha256;
    ensure!(
        target.length == expected.length
            && target_sha.len() == 32
            && hex::encode(target_sha) == expected.sha256,
        "Artifact target does not match release metadata"
    );

    let stream = repository
        .read_target(&target_name)
        .await
        .context("Failed to read artifact target")?
        .ok_or_else(|| anyhow!("Channel pointer references missing artifact target"))?;

    let artifact_dir = ensure_private_dir(artifact_dir)?;
    let final_path = artifact_dir.join(&expected.name);
    ensure!(
        final_path.parent() == Some(artifact_dir.as_path()),
        "Artifact destination escapes staging directory"
    );
    let temp_path = artifact_dir.join(format!(".factorix-artifact-{}.tmp", Uuid::new_v4()));
    let mut open_options = fs::OpenOptions::new();
    open_options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        open_options.mode(0o600);
    }
    let mut file = open_options
        .open(&temp_path)
        .with_context(|| format!("Could not create temporary artifact file in {}", artifact_dir.display()))?;

    let mut stream = Box::pin(stream);
    let mut digest = Sha256::new();
    let mut total: u64 = 0;
    let write_result: Result<()> = async {
        while let Some(chunk_result) = stream.next().await {
            let chunk = chunk_result.context("Artifact download verification failed")?;
            total = total
                .checked_add(chunk.len() as u64)
                .ok_or_else(|| anyhow!("Artifact length overflow"))?;
            ensure!(
                total <= expected.length,
                "Artifact exceeds its expected bounded length"
            );
            file.write_all(&chunk)
                .context("Could not write staged artifact")?;
            digest.update(&chunk[..]);
        }
        file.flush().context("Could not flush staged artifact")?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(fs::Permissions::from_mode(0o600))
                .context("Could not restrict staged artifact permissions")?;
        }
        file.sync_all()
            .context("Could not sync staged artifact to disk")?;
        Ok(())
    }
    .await;
    drop(file);
    if let Err(error) = write_result {
        let _ = fs::remove_file(&temp_path);
        return Err(error);
    }

    let actual_sha = hex::encode(digest.finalize());
    if total != expected.length || actual_sha != expected.sha256 {
        let _ = fs::remove_file(&temp_path);
        bail!("Artifact length or SHA-256 mismatch")
    }

    if let Ok(meta) = fs::symlink_metadata(&final_path) {
        ensure!(
            !meta.file_type().is_symlink() && meta.is_file(),
            "Artifact destination must be a regular file"
        );
        #[cfg(windows)]
        fs::remove_file(&final_path).context("Could not replace staged artifact")?;
    }
    reject_symlink_components(&artifact_dir)?;
    if let Err(error) = fs::rename(&temp_path, &final_path) {
        let _ = fs::remove_file(&temp_path);
        return Err(error).context("Could not commit staged artifact");
    }
    sync_dir(&artifact_dir)?;
    Ok(final_path)
}

// --------------------------------------------------------------------------- embedded trust root
const EMBEDDED_ROOT_INVALID: &str = "Embedded public OTA root is not valid public-only TUF root metadata";

fn is_lowercase_hex(value: &str, length: usize) -> bool {
    value.len() == length
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn validate_embedded_public_root(value: &Value) -> Result<()> {
    let top = value
        .as_object()
        .context(EMBEDDED_ROOT_INVALID)?;
    ensure!(
        top.len() == 2 && top.contains_key("signed") && top.contains_key("signatures"),
        "{}", EMBEDDED_ROOT_INVALID
    );
    let signatures = top["signatures"]
        .as_array()
        .context(EMBEDDED_ROOT_INVALID)?;
    ensure!(
        !signatures.is_empty() && signatures.len() <= 64,
        "{}", EMBEDDED_ROOT_INVALID
    );
    for signature in signatures {
        let object = signature
            .as_object()
            .context(EMBEDDED_ROOT_INVALID)?;
        ensure!(
            object.len() == 2
                && object.contains_key("keyid")
                && object.contains_key("sig")
                && signature["keyid"].as_str().is_some_and(|id| is_lowercase_hex(id, 64))
                && signature["sig"].as_str().is_some_and(|sig| is_lowercase_hex(sig, 128)),
            "{}", EMBEDDED_ROOT_INVALID
        );
    }
    let signed = top["signed"].as_object().context(EMBEDDED_ROOT_INVALID)?;
    const SIGNED_FIELDS: [&str; 7] = [
        "_type", "consistent_snapshot", "expires", "keys", "roles", "spec_version", "version",
    ];
    ensure!(
        signed.len() == SIGNED_FIELDS.len()
            && SIGNED_FIELDS.iter().all(|field| signed.contains_key(*field)),
        "{}", EMBEDDED_ROOT_INVALID
    );
    ensure!(
        signed["_type"].as_str() == Some("root")
            && signed["consistent_snapshot"].as_bool() == Some(true)
            && signed["spec_version"]
                .as_str()
                .is_some_and(|value| !value.is_empty() && value.len() <= 32)
            && signed["version"].as_u64().is_some_and(|version| version >= 1)
            && signed["expires"]
                .as_str()
                .is_some_and(|value| !value.is_empty() && value.len() <= 64),
        "{}", EMBEDDED_ROOT_INVALID
    );
    let keys = signed["keys"].as_object().context(EMBEDDED_ROOT_INVALID)?;
    ensure!(
        !keys.is_empty() && keys.len() <= 1024,
        "{}", EMBEDDED_ROOT_INVALID
    );
    for (keyid, key) in keys {
        ensure!(is_lowercase_hex(keyid, 64), "{}", EMBEDDED_ROOT_INVALID);
        let object = key.as_object().context(EMBEDDED_ROOT_INVALID)?;
        ensure!(
            object.len() == 3
                && object.contains_key("keytype")
                && object.contains_key("scheme")
                && object.contains_key("keyval")
                && key["keytype"].as_str() == Some("ed25519")
                && key["scheme"].as_str() == Some("ed25519"),
            "{}", EMBEDDED_ROOT_INVALID
        );
        let keyval = key["keyval"].as_object().context(EMBEDDED_ROOT_INVALID)?;
        ensure!(
            keyval.len() == 1
                && keyval.contains_key("public")
                && keyval["public"]
                    .as_str()
                    .is_some_and(|public| is_lowercase_hex(public, 64)),
            "{}", EMBEDDED_ROOT_INVALID
        );
    }
    let roles = signed["roles"].as_object().context(EMBEDDED_ROOT_INVALID)?;
    const ROLE_NAMES: [&str; 4] = ["root", "snapshot", "targets", "timestamp"];
    ensure!(
        roles.len() == ROLE_NAMES.len()
            && ROLE_NAMES.iter().all(|role| roles.contains_key(*role)),
        "{}", EMBEDDED_ROOT_INVALID
    );
    for role in roles.values() {
        let object = role.as_object().context(EMBEDDED_ROOT_INVALID)?;
        ensure!(
            object.len() == 2
                && object.contains_key("keyids")
                && object.contains_key("threshold"),
            "{}", EMBEDDED_ROOT_INVALID
        );
        let keyids = role["keyids"].as_array().context(EMBEDDED_ROOT_INVALID)?;
        ensure!(
            !keyids.is_empty() && keyids.len() <= keys.len(),
            "{}", EMBEDDED_ROOT_INVALID
        );
        let mut unique = BTreeSet::new();
        for keyid in keyids {
            let keyid = keyid.as_str().context(EMBEDDED_ROOT_INVALID)?;
            ensure!(
                is_lowercase_hex(keyid, 64)
                    && keys.contains_key(keyid)
                    && unique.insert(keyid),
                "{}", EMBEDDED_ROOT_INVALID
            );
        }
        let threshold = role["threshold"]
            .as_u64()
            .context(EMBEDDED_ROOT_INVALID)?;
        ensure!(
            threshold >= 1 && threshold <= keyids.len() as u64,
            "{}", EMBEDDED_ROOT_INVALID
        );
    }
    Ok(())
}

fn embedded_public_root(bytes: &[u8]) -> Result<Option<&[u8]>> {
    ensure!(
        bytes.len() <= MAX_METADATA_BYTES,
        "Embedded public OTA root exceeds its size bound"
    );
    if bytes.trim_ascii() == b"null" {
        return Ok(None);
    }
    let value = parse_json_strict(bytes, MAX_METADATA_BYTES, "embedded public OTA root")
        .map_err(|_| anyhow!(EMBEDDED_ROOT_INVALID))?;
    validate_embedded_public_root(&value)?;
    Ok(Some(bytes))
}

fn resolve_root_source(source: &RootSource) -> Result<Vec<u8>> {
    match source {
        RootSource::CallerFile(path) => {
            read_bounded_regular(path, MAX_METADATA_BYTES, "pinned root metadata")
        }
        RootSource::Embedded => embedded_public_root(EMBEDDED_PUBLIC_ROOT)?
            .map(|bytes| bytes.to_vec())
            .ok_or_else(|| anyhow!("No public OTA root is embedded in this build")),
    }
}

/// Report the compile-time public root pin shape and digest without granting authority.
pub fn trust_anchor_status() -> Result<Value> {
    let embedded = embedded_public_root(EMBEDDED_PUBLIC_ROOT)?;
    Ok(json!({
        "configured": embedded.is_some(),
        "root_sha256": embedded.map(sha256_hex),
        "source": "embedded_build",
        "apply_authorized": false,
    }))
}

// --------------------------------------------------------------------------- JSON/schema
fn parse_json_strict(raw: &[u8], max_bytes: usize, label: &str) -> Result<Value> {
    ensure!(
        !raw.is_empty() && raw.len() <= max_bytes,
        "{label} is empty or exceeds its size bound"
    );
    let text = std::str::from_utf8(raw).map_err(|_| anyhow!("{label} is not valid UTF-8"))?;
    let mut deserializer = serde_json::Deserializer::from_str(text);
    UniqueJsonValue::deserialize(&mut deserializer)
        .map_err(|error| anyhow!("Malformed {label}: {error}"))?;
    deserializer
        .end()
        .map_err(|error| anyhow!("Malformed {label}: {error}"))?;
    serde_json::from_slice(raw).map_err(|error| anyhow!("Malformed {label}: {error}"))
}

struct UniqueJsonValue;

impl<'de> Deserialize<'de> for UniqueJsonValue {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct Visitor;
        impl<'de> serde::de::Visitor<'de> for Visitor {
            type Value = UniqueJsonValue;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("strict JSON value")
            }

            fn visit_bool<E>(self, _: bool) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_i64<E>(self, _: i64) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_u64<E>(self, _: u64) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_f64<E>(self, _: f64) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_str<E>(self, _: &str) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_string<E>(self, _: String) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_unit<E>(self) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_none<E>(self) -> std::result::Result<Self::Value, E> {
                Ok(UniqueJsonValue)
            }
            fn visit_seq<A>(self, mut seq: A) -> std::result::Result<Self::Value, A::Error>
            where
                A: serde::de::SeqAccess<'de>,
            {
                while seq.next_element::<UniqueJsonValue>()?.is_some() {}
                Ok(UniqueJsonValue)
            }
            fn visit_map<A>(self, mut map: A) -> std::result::Result<Self::Value, A::Error>
            where
                A: serde::de::MapAccess<'de>,
            {
                let mut keys = HashSet::new();
                while let Some(key) = map.next_key::<String>()? {
                    if !keys.insert(key.clone()) {
                        return Err(serde::de::Error::custom(format!(
                            "Duplicate JSON key: {key}"
                        )));
                    }
                    let _ = map.next_value::<UniqueJsonValue>()?;
                }
                Ok(UniqueJsonValue)
            }
        }
        deserializer.deserialize_any(Visitor)
    }
}

fn expect_object<'a>(
    value: &'a Value,
    required: &[&str],
    label: &str,
) -> Result<&'a Map<String, Value>> {
    let object = value
        .as_object()
        .ok_or_else(|| anyhow!("{label} must be an object"))?;
    let allowed: BTreeSet<&str> = required.iter().copied().collect();
    let mut missing: Vec<&str> = required
        .iter()
        .copied()
        .filter(|key| !object.contains_key(*key))
        .collect();
    missing.sort_unstable();
    let mut extra: Vec<&str> = object
        .keys()
        .filter(|key| !allowed.contains(key.as_str()))
        .map(String::as_str)
        .collect();
    extra.sort_unstable();
    if !missing.is_empty() || !extra.is_empty() {
        bail!("{label} has unexpected fields (missing={missing:?}, extra={extra:?})");
    }
    Ok(object)
}

fn expect_str(
    value: &Value,
    name: &str,
    max_len: usize,
    pattern: Option<&Regex>,
) -> Result<String> {
    let text = value.as_str().ok_or_else(|| anyhow!("Invalid {name}"))?;
    let length = text.chars().count();
    ensure!(
        length >= 1 && length <= max_len,
        "Invalid {name}"
    );
    if let Some(pattern) = pattern {
        ensure!(pattern.is_match(text), "Invalid {name}");
    }
    Ok(text.to_owned())
}

fn expect_int(value: &Value, name: &str, minimum: u64, maximum: u64) -> Result<u64> {
    let number = value.as_u64().ok_or_else(|| anyhow!("Invalid {name}"))?;
    ensure!(number >= minimum && number <= maximum, "Invalid {name}");
    Ok(number)
}

fn expect_version(value: &Value, name: &str) -> Result<String> {
    let text = expect_str(value, name, 80, Some(version_regex()))?;
    parse_strict_version(&text, name)?;
    Ok(text)
}

fn parse_strict_version(value: &str, name: &str) -> Result<Version> {
    validate_version_str(value, name)?;
    let parsed = Version::parse(value).map_err(|_| anyhow!("Invalid {name}"))?;
    ensure!(parsed.build.is_empty(), "Invalid {name}");
    Ok(parsed)
}

fn validate_version_str(value: &str, name: &str) -> Result<()> {
    let length = value.chars().count();
    ensure!(
        (1..=80).contains(&length) && version_regex().is_match(value),
        "Invalid {name}"
    );
    Ok(())
}

fn version_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\A[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?\z")
            .expect("valid version regex")
    })
}

fn sha256_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A[0-9a-f]{64}\z").expect("valid sha256 regex"))
}

fn commit_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\A[0-9a-f]{40}\z").expect("valid commit regex"))
}

fn artifact_name_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip\z").expect("valid artifact regex")
    })
}

fn oci_reference_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\A[a-z0-9][a-z0-9._/-]{0,191}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,127})\z")
            .expect("valid OCI reference regex")
    })
}

fn oci_digest_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\Asha256:[0-9a-f]{64}\z").expect("valid OCI digest regex"))
}

fn validate_artifact_value(value: &Value) -> Result<Artifact> {
    let object = expect_object(value, &["name", "length", "sha256"], "artifact")?;
    let name = expect_str(
        object.get("name").expect("validated field"),
        "artifact.name",
        128,
        Some(artifact_name_regex()),
    )?;
    let length = expect_int(
        object.get("length").expect("validated field"),
        "artifact.length",
        1,
        MAX_ARTIFACT_BYTES,
    )?;
    let sha256 = expect_str(
        object.get("sha256").expect("validated field"),
        "artifact.sha256",
        64,
        Some(sha256_regex()),
    )?;
    Ok(Artifact {
        name,
        length,
        sha256,
    })
}

fn validate_oci_value(value: &Value) -> Result<Oci> {
    let object = expect_object(
        value,
        &["reference", "manifest_digest", "config_identity"],
        "oci",
    )?;
    let reference = expect_str(
        object.get("reference").expect("validated field"),
        "oci.reference",
        256,
        Some(oci_reference_regex()),
    )?;
    let manifest_digest = expect_str(
        object.get("manifest_digest").expect("validated field"),
        "oci.manifest_digest",
        71,
        Some(oci_digest_regex()),
    )?;
    let config_identity = expect_str(
        object.get("config_identity").expect("validated field"),
        "oci.config_identity",
        71,
        Some(oci_digest_regex()),
    )?;
    Ok(Oci {
        reference,
        manifest_digest,
        config_identity,
    })
}

fn validate_remote_oci_value(value: &Value) -> Result<RemoteOci> {
    let object = expect_object(
        value,
        &[
            "repository",
            "platform",
            "manifest_digest",
            "config_identity",
            "manifest_length",
        ],
        "remote_oci",
    )?;
    let repository = expect_str(
        object.get("repository").expect("validated field"),
        "remote_oci.repository",
        256,
        None,
    )?;
    ensure!(
        repository == REMOTE_REPOSITORY_STAGING || repository == REMOTE_REPOSITORY_INTERNAL,
        "Unsupported remote OCI repository"
    );
    let platform = expect_str(
        object.get("platform").expect("validated field"),
        "remote_oci.platform",
        32,
        None,
    )?;
    ensure!(platform == PLATFORM_LINUX_AMD64, "Unsupported remote OCI platform");
    let manifest_digest = expect_str(
        object.get("manifest_digest").expect("validated field"),
        "remote_oci.manifest_digest",
        71,
        Some(oci_digest_regex()),
    )?;
    let config_identity = expect_str(
        object.get("config_identity").expect("validated field"),
        "remote_oci.config_identity",
        71,
        Some(oci_digest_regex()),
    )?;
    let manifest_length = expect_int(
        object.get("manifest_length").expect("validated field"),
        "remote_oci.manifest_length",
        1,
        MAX_REMOTE_MANIFEST_BYTES,
    )?;
    Ok(RemoteOci {
        repository,
        platform,
        manifest_digest,
        config_identity,
        manifest_length,
    })
}

fn ensure_remote_oci_for_channel(release: &ReleaseMetadata, channel: Channel) -> Result<()> {
    if let Some(remote) = &release.remote_oci {
        let expected = match channel {
            Channel::Staging => REMOTE_REPOSITORY_STAGING,
            Channel::Internal => REMOTE_REPOSITORY_INTERNAL,
        };
        ensure!(
            remote.repository == expected,
            "Remote OCI repository does not match channel"
        );
    }
    Ok(())
}

fn validate_compatibility_value(value: &Value) -> Result<Compatibility> {
    let object = expect_object(
        value,
        &["minimum_agent", "minimum_config_schema"],
        "compatibility",
    )?;
    let minimum_agent = expect_version(
        object.get("minimum_agent").expect("validated field"),
        "compatibility.minimum_agent",
    )?;
    let minimum_config_schema = expect_int(
        object
            .get("minimum_config_schema")
            .expect("validated field"),
        "compatibility.minimum_config_schema",
        1,
        MAX_CONFIG_SCHEMA,
    )?;
    Ok(Compatibility {
        minimum_agent,
        minimum_config_schema,
    })
}

fn validate_release_metadata_value(
    value: &Value,
    expected_version: Option<&str>,
    expected_platform: Option<&str>,
    expected_source_commit: Option<&str>,
) -> Result<ReleaseMetadata> {
    let raw = value
        .as_object()
        .ok_or_else(|| anyhow!("release metadata must be an object"))?;
    let schema_version = expect_int(
        raw.get("schema_version")
            .ok_or_else(|| anyhow!("Invalid schema_version"))?,
        "schema_version",
        1,
        2,
    )?;
    let required: &[&str] = if schema_version == 2 {
        &[
            "schema_version",
            "product",
            "version",
            "source_commit",
            "platform",
            "artifact",
            "oci",
            "remote_oci",
            "compatibility",
        ]
    } else {
        &[
            "schema_version",
            "product",
            "version",
            "source_commit",
            "platform",
            "artifact",
            "oci",
            "compatibility",
        ]
    };
    let object = expect_object(value, required, "release metadata")?;
    ensure!(
        object.get("product").and_then(Value::as_str) == Some(PRODUCT),
        "Unsupported product"
    );
    let version = expect_version(
        object.get("version").expect("validated field"),
        "version",
    )?;
    let source_commit = expect_str(
        object.get("source_commit").expect("validated field"),
        "source_commit",
        40,
        Some(commit_regex()),
    )?;
    let platform = expect_str(
        object.get("platform").expect("validated field"),
        "platform",
        32,
        None,
    )?;
    ensure!(platform == PLATFORM_LINUX_AMD64, "Unsupported platform");
    let artifact = validate_artifact_value(object.get("artifact").expect("validated field"))?;
    let oci = validate_oci_value(object.get("oci").expect("validated field"))?;
    let compatibility =
        validate_compatibility_value(object.get("compatibility").expect("validated field"))?;
    let remote_oci = if schema_version == 2 {
        let remote = validate_remote_oci_value(
            object.get("remote_oci").expect("validated field"),
        )?;
        ensure!(
            remote.platform == platform,
            "Remote OCI platform mismatch"
        );
        ensure!(
            artifact.name.ends_with("-online.zip"),
            "Remote OCI release requires an online-dependency artifact"
        );
        ensure!(
            remote.config_identity == oci.config_identity,
            "Remote OCI config identity mismatch"
        );
        Some(remote)
    } else {
        None
    };
    if let Some(expected) = expected_version {
        ensure!(version == expected, "Version mismatch");
    }
    if let Some(expected) = expected_platform {
        ensure!(platform == expected, "Platform mismatch");
    }
    if let Some(expected) = expected_source_commit {
        ensure!(source_commit == expected, "Source commit mismatch");
    }
    Ok(ReleaseMetadata {
        schema_version,
        product: PRODUCT.to_owned(),
        version,
        source_commit,
        platform,
        artifact,
        oci,
        remote_oci,
        compatibility,
    })
}

fn validate_pointer_value(value: &Value, expected_channel: &str) -> Result<ChannelPointer> {
    let object = expect_object(
        value,
        &[
            "schema_version",
            "product",
            "channel",
            "action",
            "sequence",
            "version",
            "platform",
            "source_commit",
            "artifact",
            "oci",
            "compatibility",
            "release_target",
            "release_metadata_sha256",
            "withdrawn_version",
        ],
        "channel pointer",
    )?;
    let schema_version = expect_int(
        object.get("schema_version").expect("validated field"),
        "schema_version",
        1,
        1,
    )?;
    ensure!(
        object.get("product").and_then(Value::as_str) == Some(PRODUCT),
        "Unsupported product"
    );
    let channel = expect_str(
        object.get("channel").expect("validated field"),
        "channel",
        32,
        None,
    )?;
    ensure!(
        channel == "staging" || channel == "internal",
        "Unsupported channel"
    );
    ensure!(channel == expected_channel, "Channel mismatch");
    let action = match object
        .get("action")
        .and_then(Value::as_str)
        .ok_or_else(|| anyhow!("Unsupported channel action"))?
    {
        "publish" => PointerAction::Publish,
        "promote" => PointerAction::Promote,
        "withdraw" => PointerAction::Withdraw,
        _ => bail!("Unsupported channel action"),
    };
    let sequence = expect_int(
        object.get("sequence").expect("validated field"),
        "sequence",
        1,
        MAX_SEQUENCE,
    )?;

    if action == PointerAction::Withdraw {
        let withdrawn_version = expect_version(
            object
                .get("withdrawn_version")
                .expect("validated field"),
            "withdrawn_version",
        )?;
        for field in [
            "version",
            "platform",
            "source_commit",
            "artifact",
            "oci",
            "compatibility",
            "release_target",
            "release_metadata_sha256",
        ] {
            ensure!(
                object.get(field).expect("validated field").is_null(),
                "Withdraw pointer must not include {field}"
            );
        }
        return Ok(ChannelPointer {
            schema_version,
            product: PRODUCT.to_owned(),
            channel,
            action,
            sequence,
            version: None,
            platform: None,
            source_commit: None,
            artifact: None,
            oci: None,
            compatibility: None,
            release_target: None,
            release_metadata_sha256: None,
            withdrawn_version: Some(withdrawn_version),
        });
    }

    ensure!(
        object
            .get("withdrawn_version")
            .expect("validated field")
            .is_null(),
        "Active channel pointer must not include withdrawn_version"
    );
    let version = expect_version(
        object.get("version").expect("validated field"),
        "version",
    )?;
    let source_commit = expect_str(
        object.get("source_commit").expect("validated field"),
        "source_commit",
        40,
        Some(commit_regex()),
    )?;
    let platform = expect_str(
        object.get("platform").expect("validated field"),
        "platform",
        32,
        None,
    )?;
    ensure!(platform == PLATFORM_LINUX_AMD64, "Unsupported platform");
    let artifact = validate_artifact_value(object.get("artifact").expect("validated field"))?;
    let oci = validate_oci_value(object.get("oci").expect("validated field"))?;
    let compatibility =
        validate_compatibility_value(object.get("compatibility").expect("validated field"))?;
    let release_target = expect_str(
        object.get("release_target").expect("validated field"),
        "release_target",
        256,
        None,
    )?;
    let release_metadata_sha256 = expect_str(
        object
            .get("release_metadata_sha256")
            .expect("validated field"),
        "release_metadata_sha256",
        64,
        Some(sha256_regex()),
    )?;
    Ok(ChannelPointer {
        schema_version,
        product: PRODUCT.to_owned(),
        channel,
        action,
        sequence,
        version: Some(version),
        platform: Some(platform),
        source_commit: Some(source_commit),
        artifact: Some(artifact),
        oci: Some(oci),
        compatibility: Some(compatibility),
        release_target: Some(release_target),
        release_metadata_sha256: Some(release_metadata_sha256),
        withdrawn_version: None,
    })
}

fn release_target_path(version: &str, platform: &str) -> Result<String> {
    validate_version_str(version, "version")?;
    ensure!(platform == PLATFORM_LINUX_AMD64, "Unsupported platform");
    Ok(format!(
        "releases/{version}/{}/release.json",
        platform.replace('/', "-")
    ))
}

fn package_provenance_target_path(version: &str, platform: &str) -> Result<String> {
    validate_version_str(version, "version")?;
    ensure!(platform == PLATFORM_LINUX_AMD64, "Unsupported platform");
    Ok(format!(
        "releases/{version}/{}/package-provenance.json",
        platform.replace('/', "-")
    ))
}

fn artifact_target_path(version: &str, platform: &str, artifact_name: &str) -> Result<String> {
    validate_version_str(version, "version")?;
    ensure!(platform == PLATFORM_LINUX_AMD64, "Unsupported platform");
    ensure!(
        artifact_name_regex().is_match(artifact_name),
        "Invalid artifact name"
    );
    Ok(format!(
        "artifacts/{version}/{}/{artifact_name}",
        platform.replace('/', "-")
    ))
}

fn sha256_hex(data: &[u8]) -> String {
    hex::encode(Sha256::digest(data))
}

// --------------------------------------------------------------------------- repository location/transport
#[derive(Debug, Clone)]
struct RepositoryLocation {
    metadata_base: Url,
    targets_base: Url,
    local_metadata_dir: Option<PathBuf>,
    local_targets_dir: Option<PathBuf>,
}

impl RepositoryLocation {
    fn parse(repository: &str, channel: Channel) -> Result<Self> {
        ensure!(
            !repository.is_empty(),
            "Supply a trusted repository path or URL using --repository"
        );
        if let Some((scheme, _)) = repository.split_once("://") {
            return match scheme.to_ascii_lowercase().as_str() {
                "http" | "https" => Self::from_remote_url(repository, channel),
                "file" => {
                    let url = Url::parse(repository).context("Invalid repository file URL")?;
                    ensure!(
                        url.host().is_none()
                            || url.host_str() == Some("localhost"),
                        "Repository file URL must not include a remote host"
                    );
                    ensure!(
                        url.username().is_empty()
                            && url.password().is_none()
                            && url.query().is_none()
                            && url.fragment().is_none(),
                        "Repository file URL must not include credentials, query or fragment"
                    );
                    let path = url
                        .to_file_path()
                        .map_err(|_| anyhow!("Invalid repository file URL"))?;
                    Self::from_local_path(&path, channel)
                }
                _ => bail!("Unsupported repository URL scheme"),
            };
        }
        Self::from_local_path(Path::new(repository), channel)
    }

    fn from_local_path(repository: &Path, channel: Channel) -> Result<Self> {
        let repository = absolute_path(repository)?;
        reject_symlink_components(&repository)?;
        ensure!(
            repository.is_dir(),
            "TUF repository directory does not exist"
        );
        let channel_dir = repository.join(channel.as_str());
        ensure!(
            channel_dir.is_dir(),
            "TUF repository channel directory is missing"
        );
        reject_symlink_components(&channel_dir)?;
        let metadata_dir = channel_dir.join("metadata");
        let targets_dir = channel_dir.join("targets");
        for dir in [&metadata_dir, &targets_dir] {
            reject_symlink_components(dir)?;
            ensure!(
                dir.is_dir(),
                "TUF repository metadata/targets directory is missing"
            );
        }
        let metadata_base = Url::from_directory_path(&metadata_dir)
            .map_err(|_| anyhow!("Could not build local metadata URL"))?;
        let targets_base = Url::from_directory_path(&targets_dir)
            .map_err(|_| anyhow!("Could not build local targets URL"))?;
        Ok(Self {
            metadata_base,
            targets_base,
            local_metadata_dir: Some(metadata_dir),
            local_targets_dir: Some(targets_dir),
        })
    }

    fn from_remote_url(repository: &str, channel: Channel) -> Result<Self> {
        let url = Url::parse(repository).map_err(|_| anyhow!("Invalid repository URL"))?;
        // Never include the input URL in errors: it may carry query credentials.
        ensure!(
            url.username().is_empty() && url.password().is_none(),
            "Repository URL must not include credentials"
        );
        ensure!(
            url.query().is_none() && url.fragment().is_none(),
            "Repository URL must not include query or fragment"
        );
        let host = url.host().context("Repository URL is missing a host")?;
        match url.scheme() {
            "https" => {}
            "http" => {
                let loopback = match host {
                    Host::Ipv4(ip) => ip.is_loopback(),
                    Host::Ipv6(ip) => ip.is_loopback(),
                    Host::Domain(domain) => domain.eq_ignore_ascii_case("localhost"),
                };
                ensure!(
                    loopback,
                    "Repository URL must use https (http is allowed only for loopback tests)"
                );
            }
            _ => bail!("Unsupported repository URL scheme"),
        }
        let base = if url.as_str().ends_with('/') {
            url
        } else {
            Url::parse(&format!("{}/", url.as_str()))
                .map_err(|_| anyhow!("Invalid repository URL"))?
        };
        let metadata_base = base
            .join(&format!("{}/metadata/", channel.as_str()))
            .map_err(|_| anyhow!("Invalid repository metadata URL"))?;
        let targets_base = base
            .join(&format!("{}/targets/", channel.as_str()))
            .map_err(|_| anyhow!("Invalid repository targets URL"))?;
        for built in [&metadata_base, &targets_base] {
            ensure!(
                built.scheme() == base.scheme()
                    && built.host() == base.host()
                    && built.port() == base.port()
                    && built.query().is_none()
                    && built.fragment().is_none()
                    && built.username().is_empty()
                    && built.password().is_none(),
                "Repository URL is invalid"
            );
        }
        Ok(Self {
            metadata_base,
            targets_base,
            local_metadata_dir: None,
            local_targets_dir: None,
        })
    }
}

#[derive(Debug, Clone)]
struct FactorixTransport {
    metadata_base: Url,
    targets_base: Url,
    local_metadata_dir: Option<PathBuf>,
    local_targets_dir: Option<PathBuf>,
    client: Option<reqwest::Client>,
}

impl FactorixTransport {
    fn new(location: &RepositoryLocation) -> Result<Self> {
        let client = if location.local_metadata_dir.is_none() {
            Some(
                reqwest::Client::builder()
                    .redirect(reqwest::redirect::Policy::none())
                    .no_proxy()
                    .connect_timeout(Duration::from_secs(10))
                    .timeout(Duration::from_secs(120))
                    .build()
                    .context("Could not initialize repository HTTP client")?,
            )
        } else {
            None
        };
        Ok(Self {
            metadata_base: location.metadata_base.clone(),
            targets_base: location.targets_base.clone(),
            local_metadata_dir: location.local_metadata_dir.clone(),
            local_targets_dir: location.local_targets_dir.clone(),
            client,
        })
    }
}

#[derive(Clone, Copy)]
enum FetchKind {
    Metadata,
    Targets,
}

#[tough::async_trait]
impl Transport for FactorixTransport {
    async fn fetch(&self, url: Url) -> std::result::Result<TransportStream, TransportError> {
        let sanitized = sanitized_url(&url);
        if !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
        {
            return Err(TransportError::new(TransportErrorKind::Other, &sanitized));
        }
        let (kind, relative) = if let Some(relative) = url
            .as_str()
            .strip_prefix(self.metadata_base.as_str())
        {
            (FetchKind::Metadata, relative.to_owned())
        } else if let Some(relative) = url
            .as_str()
            .strip_prefix(self.targets_base.as_str())
        {
            (FetchKind::Targets, relative.to_owned())
        } else {
            return Err(TransportError::new(TransportErrorKind::Other, &sanitized));
        };

        let final_relative = match kind {
            FetchKind::Metadata => {
                validate_relative_path(&relative).map_err(|_| {
                    TransportError::new(TransportErrorKind::Other, &sanitized)
                })?;
                relative
            }
            FetchKind::Targets => translate_target_relative(&relative).map_err(|_| {
                TransportError::new(TransportErrorKind::Other, &sanitized)
            })?,
        };
        let parts = validate_relative_path(&final_relative).map_err(|_| {
            TransportError::new(TransportErrorKind::Other, &sanitized)
        })?;

        let local_root = match kind {
            FetchKind::Metadata => self.local_metadata_dir.as_ref(),
            FetchKind::Targets => self.local_targets_dir.as_ref(),
        };
        if let Some(root) = local_root {
            let mut path = root.clone();
            for part in &parts {
                path.push(part);
            }
            // Reject symlinks or non-regular files along the resolved path.
            let mut current = root.clone();
            for part in &parts {
                current.push(part);
                match tokio::fs::symlink_metadata(&current).await {
                    Ok(metadata) => {
                        if metadata.file_type().is_symlink() {
                            return Err(TransportError::new(TransportErrorKind::Other, &sanitized));
                        }
                        if current == path {
                            if !metadata.is_file() {
                                return Err(TransportError::new(
                                    TransportErrorKind::Other,
                                    &sanitized,
                                ));
                            }
                        } else if !metadata.is_dir() {
                            return Err(TransportError::new(
                                TransportErrorKind::Other,
                                &sanitized,
                            ));
                        }
                    }
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                        return Err(TransportError::new(
                            TransportErrorKind::FileNotFound,
                            &sanitized,
                        ));
                    }
                    Err(_) => {
                        return Err(TransportError::new(TransportErrorKind::Other, &sanitized));
                    }
                }
            }
            let file = match tokio::fs::File::open(&path).await {
                Ok(file) => file,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    return Err(TransportError::new(
                        TransportErrorKind::FileNotFound,
                        &sanitized,
                    ));
                }
                Err(error) => {
                    return Err(TransportError::new_with_cause(
                        TransportErrorKind::Other,
                        &sanitized,
                        error,
                    ));
                }
            };
            let stream = futures_util::stream::unfold(
                (file, vec![0u8; 64 * 1024], sanitized),
                |(mut file, mut buffer, url_for_error)| async move {
                    match tokio::io::AsyncReadExt::read(&mut file, &mut buffer).await {
                        Ok(0) => None,
                        Ok(read) => Some((
                            Ok(Bytes::copy_from_slice(&buffer[..read])),
                            (file, buffer, url_for_error),
                        )),
                        Err(error) => Some((
                            Err(TransportError::new_with_cause(
                                TransportErrorKind::Other,
                                &url_for_error,
                                error,
                            )),
                            (file, buffer, url_for_error),
                        )),
                    }
                },
            );
            return Ok(Box::pin(stream));
        }

        let client = self
            .client
            .as_ref()
            .ok_or_else(|| TransportError::new(TransportErrorKind::Other, &sanitized))?;
        let mut final_url = url.clone();
        if matches!(kind, FetchKind::Targets) {
            let new_path = format!("{}{}", self.targets_base.path(), final_relative);
            final_url.set_path(&new_path);
            final_url.set_query(None);
            final_url.set_fragment(None);
        }
        let final_sanitized = sanitized_url(&final_url);
        let response = client
            .get(final_url)
            .send()
            .await
            .map_err(|error| {
                TransportError::new_with_cause(TransportErrorKind::Other, &final_sanitized, error)
            })?;
        if !response.status().is_success() {
            let kind = if response.status() == reqwest::StatusCode::NOT_FOUND {
                TransportErrorKind::FileNotFound
            } else {
                TransportErrorKind::Other
            };
            return Err(TransportError::new(kind, &final_sanitized));
        }
        let stream = futures_util::stream::unfold(
            (response, final_sanitized),
            |(mut response, url_for_error)| async move {
                match response.chunk().await {
                    Ok(Some(chunk)) => Some((Ok(chunk), (response, url_for_error))),
                    Ok(None) => None,
                    Err(error) => Some((
                        Err(TransportError::new_with_cause(
                            TransportErrorKind::Other,
                            &url_for_error,
                            error,
                        )),
                        (response, url_for_error),
                    )),
                }
            },
        );
        Ok(Box::pin(stream))
    }
}

fn validate_relative_path(relative: &str) -> Result<Vec<&str>> {
    ensure!(
        !relative.is_empty()
            && relative.len() <= 512
            && !relative.starts_with('/')
            && !relative.contains('\\')
            && !relative.contains('\0'),
        "Unsafe repository relative path"
    );
    let parts: Vec<&str> = relative.split('/').collect();
    ensure!(!parts.is_empty() && parts.len() <= 16, "Unsafe repository relative path");
    for part in &parts {
        ensure!(
            !part.is_empty()
                && *part != "."
                && *part != ".."
                && part.len() <= 255
                && part.bytes().all(|byte| {
                    byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-' | b'%')
                }),
            "Unsafe repository relative path"
        );
    }
    Ok(parts)
}

/// tough prefixes the digest to the whole resolved target name (`<sha>.<path>`),
/// while the FactoriX Python publisher stores consistent-snapshot targets as
/// `<dir>/<sha>.<basename>`. Adapt only that URL path layout; all cryptographic
/// verification remains inside tough.
fn translate_target_relative(relative: &str) -> Result<String> {
    let parts = validate_relative_path(relative)?;
    let first = parts[0];
    if first.len() > 65 {
        let prefix = &first[..64];
        if first.as_bytes()[64] == b'.'
            && prefix
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
        {
            let rest_first = &first[65..];
            ensure!(!rest_first.is_empty(), "Unsafe repository relative path");
            let hash = prefix;
            if parts.len() == 1 {
                return Ok(format!("{hash}.{rest_first}"));
            }
            let mut logical_parts = Vec::with_capacity(parts.len());
            logical_parts.push(rest_first);
            logical_parts.extend_from_slice(&parts[1..]);
            let dir = logical_parts[..logical_parts.len() - 1].join("/");
            let basename = logical_parts[logical_parts.len() - 1];
            return Ok(format!("{dir}/{hash}.{basename}"));
        }
    }
    Ok(parts.join("/"))
}

fn sanitized_url(url: &Url) -> String {
    let mut text = format!("{}://", url.scheme());
    if let Some(host) = url.host_str() {
        text.push_str(host);
    }
    if let Some(port) = url.port() {
        text.push_str(&format!(":{port}"));
    }
    text.push_str(url.path());
    text
}

// --------------------------------------------------------------------------- filesystem/state
fn absolute_path(path: &Path) -> Result<PathBuf> {
    if path.is_absolute() {
        Ok(path.to_path_buf())
    } else {
        std::path::absolute(path).context("Could not resolve path")
    }
}

fn reject_symlink_components(path: &Path) -> Result<()> {
    for ancestor in path.ancestors() {
        if ancestor.as_os_str().is_empty() {
            continue;
        }
        match fs::symlink_metadata(ancestor) {
            Ok(metadata) => {
                if metadata.file_type().is_symlink() {
                    bail!("Managed path contains a symbolic link");
                }
                #[cfg(windows)]
                {
                    use std::os::windows::fs::MetadataExt;
                    if metadata.file_attributes() & 0x400 != 0 {
                        bail!("Managed path contains a reparse point");
                    }
                }
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(error) => {
                return Err(error).context("Could not inspect path component");
            }
        }
    }
    Ok(())
}

fn ensure_private_dir(path: &Path) -> Result<PathBuf> {
    let absolute = absolute_path(path)?;
    reject_symlink_components(&absolute)?;
    if let Ok(metadata) = fs::symlink_metadata(&absolute) {
        ensure!(
            !metadata.file_type().is_symlink() && metadata.is_dir(),
            "Managed path must be a non-symlink directory"
        );
    }
    host::secure_dir(&absolute)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let metadata = fs::symlink_metadata(&absolute)?;
        ensure!(
            metadata.permissions().mode() & 0o077 == 0,
            "Managed directory must be owner-only (0700)"
        );
    }
    Ok(absolute)
}

fn validate_state_lock_metadata(metadata: &fs::Metadata, label: &str) -> Result<()> {
    ensure!(
        !metadata.file_type().is_symlink() && metadata.is_file(),
        "{label} must be a regular file"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            metadata.permissions().mode() & 0o077 == 0,
            "{label} must be owner-only (0600)"
        );
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        ensure!(
            metadata.file_attributes() & 0x400 == 0,
            "{label} must not be a reparse point"
        );
    }
    Ok(())
}

fn lock_state_dir(state_dir: &Path) -> Result<fs::File> {
    let lock_path = state_dir.join(STATE_LOCK_FILE);
    reject_symlink_components(&lock_path)?;
    match fs::symlink_metadata(&lock_path) {
        Ok(metadata) => validate_state_lock_metadata(&metadata, "State lock path")?,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(error).context("Could not inspect state lock file"),
    }
    let mut options = fs::OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let file = options
        .open(&lock_path)
        .context("Could not open state lock file")?;
    let opened = file.metadata().context("Could not inspect state lock file")?;
    validate_state_lock_metadata(&opened, "State lock file")?;
    let path_after = fs::symlink_metadata(&lock_path)
        .context("Could not re-inspect state lock file")?;
    validate_state_lock_metadata(&path_after, "State lock path")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        ensure!(
            opened.dev() == path_after.dev() && opened.ino() == path_after.ino(),
            "State lock file changed while opening"
        );
    }
    FileExt::try_lock_exclusive(&file)
        .context("Another update check is using this state directory")?;
    Ok(file)
}

fn read_bounded_regular(path: &Path, max_bytes: usize, label: &str) -> Result<Vec<u8>> {
    let absolute = absolute_path(path)?;
    reject_symlink_components(&absolute)?;
    read_regular_nolink(&absolute, max_bytes, label)
}

fn read_regular_nolink(path: &Path, max_bytes: usize, label: &str) -> Result<Vec<u8>> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("Unable to inspect {label}"))?;
    ensure!(
        !metadata.file_type().is_symlink(),
        "{label} must not be a symlink"
    );
    ensure!(metadata.is_file(), "{label} is not a regular file");
    ensure!(
        metadata.len() > 0 && metadata.len() <= max_bytes as u64,
        "{label} is empty or exceeds its size bound"
    );
    let file = fs::File::open(path).with_context(|| format!("Unable to read {label}"))?;
    let mut data = Vec::with_capacity(metadata.len() as usize);
    file.take(max_bytes as u64 + 1)
        .read_to_end(&mut data)
        .with_context(|| format!("Unable to read {label}"))?;
    ensure!(
        !data.is_empty() && data.len() <= max_bytes,
        "{label} is empty or exceeds its size bound"
    );
    Ok(data)
}

fn is_safe_state_filename(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 255
        && !name.starts_with('.')
        && name.ends_with(".json")
        && name.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-' | b'%')
        })
}

struct TempDatastore {
    path: PathBuf,
}

impl Drop for TempDatastore {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

fn prepare_work_datastore(state_dir: &Path) -> Result<(TempDatastore, Vec<String>)> {
    let mut previous_files = Vec::new();
    for entry in fs::read_dir(state_dir).context("Could not inspect state directory")? {
        let entry = entry.context("Could not inspect state directory entry")?;
        let os_name = entry.file_name();
        let name = os_name
            .to_str()
            .ok_or_else(|| anyhow!("State directory contains a non-UTF-8 entry"))?
            .to_owned();
        let path = entry.path();
        let metadata = fs::symlink_metadata(&path)?;
        ensure!(
            !metadata.file_type().is_symlink(),
            "State directory must not contain symbolic links"
        );
        if name.starts_with(".work-") || name.starts_with(".tmp-") {
            if metadata.is_dir() {
                fs::remove_dir_all(&path)
                    .with_context(|| format!("Could not clean stale state directory {}", path.display()))?;
            } else if metadata.is_file() {
                fs::remove_file(&path)
                    .with_context(|| format!("Could not clean stale state file {}", path.display()))?;
            } else {
                bail!("State directory contains an unexpected entry");
            }
            continue;
        }
        ensure!(
            metadata.is_file(),
            "State directory contains an unexpected non-file entry"
        );
        if name == STATE_LOCK_FILE {
            validate_state_lock_metadata(&metadata, "State lock file")?;
            continue;
        }
        ensure!(
            is_safe_state_filename(&name),
            "State directory contains an unexpected file"
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            ensure!(
                metadata.permissions().mode() & 0o077 == 0,
                "State metadata file must be owner-only (0600)"
            );
        }
        let data = read_regular_nolink(&path, MAX_STATE_FILE_BYTES, "state metadata file")?;
        previous_files.push((name, data));
    }

    let work_path = state_dir.join(format!(".work-{}", Uuid::new_v4()));
    crate::host::secure_dir(&work_path)?;
    for (name, data) in &previous_files {
        let dest = work_path.join(name);
        write_new_private_file(&dest, data)?;
    }
    let previous_names = previous_files.into_iter().map(|(name, _)| name).collect();
    Ok((
        TempDatastore { path: work_path },
        previous_names,
    ))
}

fn write_new_private_file(path: &Path, data: &[u8]) -> Result<()> {
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options
        .open(path)
        .with_context(|| format!("Could not create state file {}", path.display()))?;
    file.write_all(data)?;
    file.sync_all()?;
    Ok(())
}

fn commit_datastore(
    state_dir: &Path,
    work_dir: &Path,
    previous_names: &[String],
) -> Result<()> {
    let mut work_files: Vec<(String, Vec<u8>)> = Vec::new();
    for entry in fs::read_dir(work_dir).context("Could not inspect temporary datastore")? {
        let entry = entry.context("Could not inspect temporary datastore entry")?;
        let os_name = entry.file_name();
        let name = os_name
            .to_str()
            .ok_or_else(|| anyhow!("Temporary datastore contains a non-UTF-8 entry"))?
            .to_owned();
        let path = entry.path();
        let metadata = fs::symlink_metadata(&path)?;
        ensure!(
            !metadata.file_type().is_symlink() && metadata.is_file(),
            "Temporary datastore entry must be a regular file"
        );
        ensure!(
            is_safe_state_filename(&name),
            "Temporary datastore contains an unexpected file"
        );
        let data = read_regular_nolink(&path, MAX_STATE_FILE_BYTES, "temporary state metadata")?;
        work_files.push((name, data));
    }
    work_files.sort_by(|left, right| left.0.cmp(&right.0));

    for (name, data) in &work_files {
        let destination = state_dir.join(name);
        if let Ok(metadata) = fs::symlink_metadata(&destination) {
            ensure!(
                !metadata.file_type().is_symlink() && metadata.is_file(),
                "State destination must be a regular file"
            );
        }
        atomic_write_state_file(&destination, data)?;
    }

    let new_names: BTreeSet<&str> = work_files.iter().map(|(name, _)| name.as_str()).collect();
    for name in previous_names {
        if !new_names.contains(name.as_str()) {
            let destination = state_dir.join(name);
            if let Ok(metadata) = fs::symlink_metadata(&destination) {
                ensure!(
                    !metadata.file_type().is_symlink() && metadata.is_file(),
                    "State destination must be a regular file"
                );
                fs::remove_file(&destination)
                    .with_context(|| format!("Could not remove stale state file {}", destination.display()))?;
            }
        }
    }
    sync_dir(state_dir)?;
    Ok(())
}

fn atomic_write_state_file(destination: &Path, data: &[u8]) -> Result<()> {
    let parent = destination
        .parent()
        .context("State file is missing its parent directory")?;
    let temp_path = parent.join(format!(".tmp-{}", Uuid::new_v4()));
    let result = (|| -> Result<()> {
        write_new_private_file(&temp_path, data)?;
        fs::rename(&temp_path, destination)
            .with_context(|| format!("Could not atomically commit {}", destination.display()))?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temp_path);
    }
    result
}

fn sync_dir(path: &Path) -> Result<()> {
    #[cfg(unix)]
    {
        fs::File::open(path)
            .with_context(|| format!("Could not open directory {} for sync", path.display()))?
            .sync_all()
            .with_context(|| format!("Could not sync directory {}", path.display()))?;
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

    use crate::docker::{DockerRunner, Output};
    use std::collections::VecDeque;
    use std::ffi::OsString;
    use std::sync::{Arc, Mutex};
    use std::time::Duration;

    const VERSION: &str = "1.0.0-beta.1";
    const VERSION2: &str = "1.0.0-beta.2";
    const COMMIT: &str = "0123456789abcdef0123456789abcdef01234567";

    fn fixtures_root() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/tuf")
    }

    fn trusted_root(name: &str) -> PathBuf {
        fixtures_root().join("trusted").join(format!("{name}-root.json"))
    }

    fn options(
        channel: Channel,
        repository: PathBuf,
        root: PathBuf,
        state_dir: PathBuf,
    ) -> UpdateCheckOptions {
        UpdateCheckOptions {
            channel,
            repository: repository.to_string_lossy().to_string(),
            root: RootSource::CallerFile(root),
            state_dir,
            artifact_out: None,
            stage_image: false,
            installed_version: None,
            current_channel: None,
        }
    }

    fn copy_dir_all(source: &Path, destination: &Path) -> Result<()> {
        fs::create_dir_all(destination)?;
        for entry in fs::read_dir(source)? {
            let entry = entry?;
            let path = entry.path();
            let target = destination.join(entry.file_name());
            if path.is_dir() {
                copy_dir_all(&path, &target)?;
            } else {
                fs::copy(&path, &target)?;
            }
        }
        Ok(())
    }

    fn temp_repo_copy(name: &str) -> (tempfile::TempDir, PathBuf) {
        let temp = tempfile::tempdir().expect("tempdir");
        let destination = temp.path().join(name);
        copy_dir_all(&fixtures_root().join(name), &destination).expect("fixture copy");
        (temp, destination)
    }

    #[tokio::test]
    async fn valid_staging_fixture_verifies_and_plans_update() {
        let state = tempfile::tempdir().unwrap();
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state.path().join("state"),
        );
        opts.installed_version = Some("0.9.0".into());
        opts.current_channel = Some(Channel::Staging);
        let output = check_update_async(opts).await.unwrap();
        assert_eq!(output["verified"], true);
        assert_eq!(output["metadata_verified"], true);
        assert_eq!(output["fresh"], true);
        assert_eq!(output["channel"], "staging");
        assert_eq!(output["action"], "publish");
        assert_eq!(output["version"], VERSION);
        assert_eq!(output["source_commit"], COMMIT);
        assert_eq!(output["platform"], "linux/amd64");
        assert_eq!(output["artifact"]["name"], format!("FactoriX-{VERSION}-linux-amd64-offline.zip"));
        assert_eq!(output["artifact_verified"], false);
        assert_eq!(output["update_available"], true);
        assert_eq!(output["version_relation"], "newer");
        assert_eq!(output["apply_authorized"], false);
        assert!(output["package_provenance"].is_null());
        assert_eq!(output["package_provenance_verified"], false);
        assert_eq!(output["metadata_versions"]["root"], 1);
        assert_eq!(output["metadata_versions"]["targets"], 2);
        assert_eq!(output["metadata_versions"]["snapshot"], 2);
        assert_eq!(output["metadata_versions"]["timestamp"], 2);
        assert_eq!(output["compatibility"]["minimum_agent"], "1.0.0");
        assert_eq!(output["compatibility"]["minimum_config_schema"], 1);

        let state_dir = state.path().join("state");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::symlink_metadata(&state_dir).unwrap().permissions().mode() & 0o077, 0);
            let timestamp = state_dir.join("timestamp.json");
            assert_eq!(fs::symlink_metadata(&timestamp).unwrap().permissions().mode() & 0o077, 0);
        }
        assert!(state_dir.join("timestamp.json").is_file());
        assert!(state_dir.join("snapshot.json").is_file());
        assert!(state_dir.join("targets.json").is_file());
        assert!(state_dir.join("root.json").is_file());
        assert!(state_dir.join("latest_known_time.json").is_file());
    }

    #[tokio::test]
    async fn update_available_is_false_when_same_version_and_channel() {
        let state = tempfile::tempdir().unwrap();
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state.path().join("state"),
        );
        opts.installed_version = Some(VERSION.into());
        opts.current_channel = Some(Channel::Staging);
        let output = check_update_async(opts).await.unwrap();
        assert_eq!(output["update_available"], false);

        let state2 = tempfile::tempdir().unwrap();
        let mut opts2 = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state2.path().join("state"),
        );
        opts2.installed_version = Some(VERSION.into());
        opts2.current_channel = Some(Channel::Internal);
        let output2 = check_update_async(opts2).await.unwrap();
        assert_eq!(output2["update_available"], false);
        assert_eq!(output2["version_relation"], "same");
        assert_eq!(output2["apply_authorized"], false);

        let state3 = tempfile::tempdir().unwrap();
        let mut newer_opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state3.path().join("state"),
        );
        newer_opts.installed_version = Some("2.0.0".into());
        let newer = check_update_async(newer_opts).await.unwrap();
        assert_eq!(newer["update_available"], false);
        assert_eq!(newer["version_relation"], "older");
        assert_eq!(newer["apply_authorized"], false);

        let state4 = tempfile::tempdir().unwrap();
        let unknown_opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state4.path().join("state"),
        );
        let unknown = check_update_async(unknown_opts).await.unwrap();
        assert_eq!(unknown["update_available"], false);
        assert_eq!(unknown["version_relation"], "unknown");
        assert_eq!(unknown["apply_authorized"], false);
        assert_eq!(unknown["artifact_verified"], false);
    }

    #[test]
    fn package_provenance_contract_is_strict_and_cross_bound() {
        assert_eq!(
            package_provenance_target_path("1.0.0-beta.1", "linux/amd64").unwrap(),
            "releases/1.0.0-beta.1/linux-amd64/package-provenance.json"
        );
        assert!(package_provenance_target_path("1.0.0-beta.1", "windows/amd64").is_err());
        let artifact = "a".repeat(64);
        let release = "b".repeat(64);
        let valid = json!({
            "schema_version": 1,
            "artifact_sha256": artifact,
            "release_metadata_sha256": release,
            "manifest_sha256": "c".repeat(64),
            "package_fingerprint": "d".repeat(64),
            "compose_sha256": "e".repeat(64),
        });
        let parsed = validate_package_provenance_value(&valid, &artifact, &release).unwrap();
        assert_eq!(parsed.schema_version, 1);
        assert_eq!(parsed.artifact_sha256, artifact);
        assert_eq!(parsed.release_metadata_sha256, release);
        assert_eq!(parsed.manifest_sha256, "c".repeat(64));
        assert_eq!(parsed.package_fingerprint, "d".repeat(64));
        assert_eq!(parsed.compose_sha256, "e".repeat(64));

        let mut missing = valid.clone();
        missing.as_object_mut().unwrap().remove("compose_sha256");
        assert!(validate_package_provenance_value(&missing, &artifact, &release).is_err());
        let mut extra = valid.clone();
        extra.as_object_mut().unwrap().insert("unexpected".into(), json!(1));
        assert!(validate_package_provenance_value(&extra, &artifact, &release).is_err());
        let mut bool_version = valid.clone();
        bool_version["schema_version"] = json!(true);
        assert!(validate_package_provenance_value(&bool_version, &artifact, &release).is_err());
        let mut uppercase = valid.clone();
        uppercase["manifest_sha256"] = json!("C".repeat(64));
        assert!(validate_package_provenance_value(&uppercase, &artifact, &release).is_err());
        let mut short = valid.clone();
        short["package_fingerprint"] = json!("d".repeat(63));
        assert!(validate_package_provenance_value(&short, &artifact, &release).is_err());
        assert!(validate_package_provenance_value(&valid, &"f".repeat(64), &release).is_err());
        assert!(validate_package_provenance_value(&valid, &artifact, &"f".repeat(64)).is_err());
    }

    #[test]
    fn strict_semver_precedence_and_rejections() {
        let beta1 = parse_strict_version("1.0.0-beta.1", "version").unwrap();
        let beta2 = parse_strict_version("1.0.0-beta.2", "version").unwrap();
        let beta10 = parse_strict_version("1.0.0-beta.10", "version").unwrap();
        let release = parse_strict_version("1.0.0", "version").unwrap();
        assert!(beta10 > beta2 && beta2 > beta1 && release > beta10);
        for bad in [
            "01.0.0",
            "1.00.0",
            "1.0.01",
            "1.0.0-beta.01",
            "18446744073709551616.0.0",
            "1.0.0+build",
            "v1.0.0",
            "1.0.0-beta..1",
        ] {
            assert!(parse_strict_version(bad, "version").is_err(), "{bad}");
        }
    }

    #[tokio::test]
    async fn artifact_download_verifies_and_writes_owner_only_file() {
        let state = tempfile::tempdir().unwrap();
        let artifact_out = state.path().join("artifacts");
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state.path().join("state"),
        );
        opts.artifact_out = Some(artifact_out.clone());
        let output = check_update_async(opts).await.unwrap();
        assert_eq!(output["artifact_verified"], true);
        let path = PathBuf::from(output["staged_artifact"].as_str().unwrap());
        assert!(path.starts_with(&artifact_out));
        assert!(path.is_file());
        let expected_name = format!("FactoriX-{VERSION}-linux-amd64-offline.zip");
        assert_eq!(path.file_name().unwrap().to_str(), Some(expected_name.as_str()));
        let bytes = fs::read(&path).unwrap();
        assert_eq!(sha256_hex(&bytes), output["artifact"]["sha256"].as_str().unwrap());
        assert_eq!(bytes.len() as u64, output["artifact"]["length"].as_u64().unwrap());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let dir_mode = fs::symlink_metadata(&artifact_out).unwrap().permissions().mode();
            let file_mode = fs::symlink_metadata(&path).unwrap().permissions().mode();
            assert_eq!(dir_mode & 0o077, 0);
            assert_eq!(file_mode & 0o077, 0);
        }
        let leftovers: Vec<_> = fs::read_dir(&artifact_out)
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().to_string())
            .filter(|name| name.starts_with(".factorix-artifact-"))
            .collect();
        assert!(leftovers.is_empty());
    }

    #[tokio::test]
    async fn persisted_rollback_state_rejects_older_metadata() {
        let temp = tempfile::tempdir().unwrap();
        let state_dir = temp.path().join("state");
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v2"),
            trusted_root("staging"),
            state_dir.clone(),
        );
        opts.installed_version = None;
        let first = check_update_async(opts).await.unwrap();
        assert_eq!(first["version"], VERSION2);
        assert_eq!(first["metadata_versions"]["timestamp"], 3);

        let mut rollback_opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state_dir.clone(),
        );
        rollback_opts.installed_version = None;
        let error = check_update_async(rollback_opts).await.unwrap_err();
        let text = format!("{error:#}").to_lowercase();
        assert!(
            text.contains("older") || text.contains("previously fetched") || text.contains("rollback"),
            "unexpected rollback error: {text}"
        );

        let mut repeat = options(
            Channel::Staging,
            fixtures_root().join("staging_v2"),
            trusted_root("staging"),
            state_dir,
        );
        repeat.installed_version = None;
        assert!(check_update_async(repeat).await.is_ok());
    }

    #[tokio::test]
    async fn tampered_timestamp_targets_and_root_are_rejected() {
        let state = tempfile::tempdir().unwrap();
        let (temp, repo) = temp_repo_copy("staging_v1");
        let timestamp_path = repo.join("staging/metadata/timestamp.json");
        let original_timestamp = fs::read(&timestamp_path).unwrap();
        let mut doc: Value = serde_json::from_slice(&original_timestamp).unwrap();
        doc["signed"]["version"] = json!(99);
        fs::write(&timestamp_path, serde_json::to_vec(&doc).unwrap()).unwrap();
        let opts = options(
            Channel::Staging,
            repo.clone(),
            trusted_root("staging"),
            state.path().join("state-ts"),
        );
        assert!(check_update_async(opts).await.is_err());
        fs::write(&timestamp_path, &original_timestamp).unwrap();

        let targets_path = repo.join("staging/metadata/2.targets.json");
        let mut targets_bytes = fs::read(&targets_path).unwrap();
        let middle = targets_bytes.len() / 2;
        targets_bytes[middle] ^= 0x01;
        fs::write(&targets_path, &targets_bytes).unwrap();
        let opts = options(
            Channel::Staging,
            repo.clone(),
            trusted_root("staging"),
            state.path().join("state-targets"),
        );
        assert!(check_update_async(opts).await.is_err());
        drop(temp);

        let tampered_root = state.path().join("tampered-root.json");
        let mut root_bytes = fs::read(trusted_root("staging")).unwrap();
        let mid = root_bytes.len() / 2;
        root_bytes[mid] ^= 0x01;
        fs::write(&tampered_root, root_bytes).unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            tampered_root,
            state.path().join("state-root"),
        );
        assert!(check_update_async(opts).await.is_err());
    }

    #[tokio::test]
    async fn wrong_root_unknown_key_and_expired_metadata_are_rejected() {
        let state = tempfile::tempdir().unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("internal"),
            state.path().join("state-wrong"),
        );
        assert!(check_update_async(opts).await.is_err());

        let opts = options(
            Channel::Staging,
            fixtures_root().join("expired"),
            trusted_root("expired"),
            state.path().join("state-expired"),
        );
        let error = check_update_async(opts).await.unwrap_err();
        assert!(
            format!("{error:#}").to_lowercase().contains("expired"),
            "unexpected expired error: {error:#}"
        );
    }

    #[tokio::test]
    async fn mixed_versions_and_nonconsistent_snapshot_are_rejected() {
        let state = tempfile::tempdir().unwrap();
        let (temp, repo) = temp_repo_copy("staging_v2");
        fs::copy(
            repo.join("staging/metadata/2.targets.json"),
            repo.join("staging/metadata/3.targets.json"),
        )
        .unwrap();
        let opts = options(
            Channel::Staging,
            repo,
            trusted_root("staging"),
            state.path().join("state-mixed"),
        );
        assert!(check_update_async(opts).await.is_err());
        drop(temp);

        let opts = options(
            Channel::Staging,
            fixtures_root().join("nonconsistent"),
            trusted_root("nonconsistent"),
            state.path().join("state-nonconsistent"),
        );
        let error = check_update_async(opts).await.unwrap_err();
        assert!(
            format!("{error:#}").to_lowercase().contains("consistent"),
            "unexpected nonconsistent error: {error:#}"
        );
    }

    #[tokio::test]
    async fn withdrawn_channel_is_reported_and_rejects_artifact_download() {
        let state = tempfile::tempdir().unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("withdrawn"),
            trusted_root("staging"),
            state.path().join("state-withdrawn"),
        );
        let output = check_update_async(opts).await.unwrap();
        assert_eq!(output["verified"], true);
        assert_eq!(output["action"], "withdraw");
        assert_eq!(output["withdrawn_version"], VERSION2);
        assert_eq!(output["update_available"], false);
        assert_eq!(output["version_relation"], Value::Null);
        assert_eq!(output["apply_authorized"], false);
        assert_eq!(output["artifact_verified"], false);
        assert!(output["package_provenance"].is_null());
        assert_eq!(output["package_provenance_verified"], false);
        assert!(output["release"].is_null());

        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("withdrawn"),
            trusted_root("staging"),
            state.path().join("state-withdrawn-artifact"),
        );
        opts.artifact_out = Some(state.path().join("artifacts"));
        let error = check_update_async(opts).await.unwrap_err();
        assert!(format!("{error:#}").to_lowercase().contains("withdrawn"));
    }

    #[tokio::test]
    async fn invalid_schema_fixtures_are_rejected_after_tuf_verification() {
        let state = tempfile::tempdir().unwrap();
        for (fixture, root_name) in [
            ("bad_unknown_field", "bad_unknown_field"),
            ("bad_platform", "bad_platform"),
            ("bad_digest", "bad_digest"),
        ] {
            let opts = options(
                Channel::Staging,
                fixtures_root().join(fixture),
                trusted_root(root_name),
                state.path().join(format!("state-{fixture}")),
            );
            assert!(
                check_update_async(opts).await.is_err(),
                "{fixture} should be rejected"
            );
        }
    }

    #[tokio::test]
    async fn tampered_or_truncated_artifact_is_rejected_without_staging_output() {
        let state = tempfile::tempdir().unwrap();
        let (temp, repo) = temp_repo_copy("staging_v1");
        let artifact_dir = repo
            .join("staging/targets/artifacts")
            .join(VERSION)
            .join("linux-amd64");
        let artifact_file = fs::read_dir(&artifact_dir)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .find(|path| path.extension().and_then(|value| value.to_str()) == Some("zip"))
            .unwrap();
        let original = fs::read(&artifact_file).unwrap();

        let mut mutated = original.clone();
        let middle = mutated.len() / 2;
        mutated[middle] ^= 0x01;
        fs::write(&artifact_file, &mutated).unwrap();
        let artifact_out = state.path().join("artifacts-mutated");
        let mut opts = options(
            Channel::Staging,
            repo.clone(),
            trusted_root("staging"),
            state.path().join("state-mutated"),
        );
        opts.artifact_out = Some(artifact_out.clone());
        assert!(check_update_async(opts).await.is_err());
        assert!(!artifact_out.join(format!("FactoriX-{VERSION}-linux-amd64-offline.zip")).exists());

        fs::write(&artifact_file, &original[..original.len() - 1]).unwrap();
        let artifact_out = state.path().join("artifacts-truncated");
        let mut opts = options(
            Channel::Staging,
            repo,
            trusted_root("staging"),
            state.path().join("state-truncated"),
        );
        opts.artifact_out = Some(artifact_out.clone());
        assert!(check_update_async(opts).await.is_err());
        assert!(!artifact_out.join(format!("FactoriX-{VERSION}-linux-amd64-offline.zip")).exists());
        drop(temp);
    }

    #[test]
    fn schema_rejects_unknown_fields_stable_wrong_platform_and_bad_digests() {
        let base_release = json!({
            "schema_version": 1,
            "product": "factorix",
            "version": VERSION,
            "source_commit": COMMIT,
            "platform": "linux/amd64",
            "artifact": {
                "name": format!("FactoriX-{VERSION}-linux-amd64-offline.zip"),
                "length": 123,
                "sha256": "a".repeat(64),
            },
            "oci": {
                "reference": format!("factorix/appliance:{VERSION}"),
                "manifest_digest": format!("sha256:{}", "b".repeat(64)),
                "config_identity": format!("sha256:{}", "c".repeat(64)),
            },
            "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
        });
        validate_release_metadata_value(&base_release, Some(VERSION), Some("linux/amd64"), Some(COMMIT)).unwrap();
        let mut extra = base_release.clone();
        extra["unexpected"] = json!(true);
        assert!(validate_release_metadata_value(&extra, None, None, None).is_err());
        let mut wrong_platform = base_release.clone();
        wrong_platform["platform"] = json!("windows/amd64");
        assert!(validate_release_metadata_value(&wrong_platform, None, None, None).is_err());
        let mut bad_digest = base_release.clone();
        bad_digest["artifact"]["sha256"] = json!("0".repeat(63));
        assert!(validate_release_metadata_value(&bad_digest, None, None, None).is_err());
        let mut bad_oci = base_release.clone();
        bad_oci["oci"]["manifest_digest"] = json!("sha256:xyz");
        assert!(validate_release_metadata_value(&bad_oci, None, None, None).is_err());
        let mut zero_length = base_release.clone();
        zero_length["artifact"]["length"] = json!(0);
        assert!(validate_release_metadata_value(&zero_length, None, None, None).is_err());
        let mut bad_version = base_release.clone();
        bad_version["version"] = json!("not-semver");
        assert!(validate_release_metadata_value(&bad_version, None, None, None).is_err());

        let release_bytes = serde_json::to_vec(&base_release).unwrap();
        let base_pointer = json!({
            "schema_version": 1,
            "product": "factorix",
            "channel": "staging",
            "action": "publish",
            "sequence": 1,
            "version": VERSION,
            "platform": "linux/amd64",
            "source_commit": COMMIT,
            "artifact": base_release["artifact"],
            "oci": base_release["oci"],
            "compatibility": base_release["compatibility"],
            "release_target": format!("releases/{VERSION}/linux-amd64/release.json"),
            "release_metadata_sha256": sha256_hex(&release_bytes),
            "withdrawn_version": null,
        });
        validate_pointer_value(&base_pointer, "staging").unwrap();
        let mut extra_pointer = base_pointer.clone();
        extra_pointer["unexpected"] = json!(1);
        assert!(validate_pointer_value(&extra_pointer, "staging").is_err());
        let mut stable_pointer = base_pointer.clone();
        stable_pointer["channel"] = json!("stable");
        assert!(validate_pointer_value(&stable_pointer, "staging").is_err());
        let mut unknown_channel = base_pointer.clone();
        unknown_channel["channel"] = json!("nightly");
        assert!(validate_pointer_value(&unknown_channel, "nightly").is_err());
        let mut wrong_platform_pointer = base_pointer.clone();
        wrong_platform_pointer["platform"] = json!("windows/amd64");
        assert!(validate_pointer_value(&wrong_platform_pointer, "staging").is_err());
        let mut bad_digest_pointer = base_pointer.clone();
        bad_digest_pointer["artifact"]["sha256"] = json!("not-hex");
        assert!(validate_pointer_value(&bad_digest_pointer, "staging").is_err());
        let mut active_with_withdrawn = base_pointer.clone();
        active_with_withdrawn["withdrawn_version"] = json!(VERSION);
        assert!(validate_pointer_value(&active_with_withdrawn, "staging").is_err());

        let withdraw_pointer = json!({
            "schema_version": 1,
            "product": "factorix",
            "channel": "staging",
            "action": "withdraw",
            "sequence": 2,
            "version": null,
            "platform": null,
            "source_commit": null,
            "artifact": null,
            "oci": null,
            "compatibility": null,
            "release_target": null,
            "release_metadata_sha256": null,
            "withdrawn_version": VERSION,
        });
        validate_pointer_value(&withdraw_pointer, "staging").unwrap();
        let mut bad_withdraw = withdraw_pointer.clone();
        bad_withdraw["artifact"] = base_pointer["artifact"].clone();
        assert!(validate_pointer_value(&bad_withdraw, "staging").is_err());

        assert!(Channel::parse("stable").is_err());
        assert!(Channel::parse("nightly").is_err());
        assert_eq!(Channel::parse("staging").unwrap(), Channel::Staging);
        assert_eq!(Channel::parse("internal").unwrap(), Channel::Internal);
    }

    #[test]
    fn strict_json_rejects_duplicate_keys_and_non_finite_values() {
        assert!(parse_json_strict(br#"{"a":1,"a":2}"#, 1024, "test").is_err());
        assert!(parse_json_strict(br#"{"a":NaN}"#, 1024, "test").is_err());
        assert!(parse_json_strict(br#"{"a":1} trailing"#, 1024, "test").is_err());
        assert!(parse_json_strict(b"", 1024, "test").is_err());
        parse_json_strict(br#"{"a":[1,{"b":"c"}]}"#, 1024, "test").unwrap();
    }

    #[test]
    fn transport_translates_python_consistent_target_layout() {
        assert_eq!(
            translate_target_relative(
                "9681c1ac5fa1343ce4eea668d461f4a95df8b836ee8b2aefc3f05b3c0da80a4c.channels/staging/current.json"
            )
            .unwrap(),
            "channels/staging/9681c1ac5fa1343ce4eea668d461f4a95df8b836ee8b2aefc3f05b3c0da80a4c.current.json"
        );
        assert_eq!(
            translate_target_relative(
                "0edbad899e73b5b28890c66c0575e223ed2c0ac480d4839ec857a4144b233d21.artifacts/1.0.0-beta.1/linux-amd64/FactoriX-1.0.0-beta.1-linux-amd64-offline.zip"
            )
            .unwrap(),
            "artifacts/1.0.0-beta.1/linux-amd64/0edbad899e73b5b28890c66c0575e223ed2c0ac480d4839ec857a4144b233d21.FactoriX-1.0.0-beta.1-linux-amd64-offline.zip"
        );
        assert_eq!(
            translate_target_relative("foo.zip").unwrap(),
            "foo.zip"
        );
        assert!(translate_target_relative("../escape").is_err());
        assert!(translate_target_relative("hash/../../escape").is_err());
    }

    struct TestHttpServer {
        addr: std::net::SocketAddr,
        stop: std::sync::Arc<std::sync::atomic::AtomicBool>,
        handle: Option<std::thread::JoinHandle<()>>,
    }

    impl TestHttpServer {
        fn start(root: PathBuf) -> Self {
            use std::io::{BufRead, BufReader, Write as _};
            let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind loopback");
            let addr = listener.local_addr().expect("server addr");
            listener.set_nonblocking(true).expect("nonblocking listener");
            let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
            let stop_thread = stop.clone();
            let handle = std::thread::spawn(move || {
                while !stop_thread.load(std::sync::atomic::Ordering::Relaxed) {
                    match listener.accept() {
                        Ok((mut stream, _)) => {
                            let mut reader = BufReader::new(stream.try_clone().expect("clone stream"));
                            let mut request_line = String::new();
                            if reader.read_line(&mut request_line).unwrap_or(0) == 0 {
                                continue;
                            }
                            loop {
                                let mut header = String::new();
                                if reader.read_line(&mut header).unwrap_or(0) == 0
                                    || header == "\r\n"
                                    || header == "\n"
                                {
                                    break;
                                }
                            }
                            let mut parts = request_line.split_whitespace();
                            let method = parts.next().unwrap_or("");
                            let target = parts.next().unwrap_or("/");
                            let path = target.split('?').next().unwrap_or("/");
                            let relative = path.trim_start_matches('/');
                            let (status, body) = if method == "GET"
                                && relative
                                    .split('/')
                                    .all(|part| !part.is_empty() && part != "." && part != "..")
                            {
                                match fs::read(root.join(relative)) {
                                    Ok(data) => (200, data),
                                    Err(_) => (404, Vec::new()),
                                }
                            } else {
                                (400, Vec::new())
                            };
                            let header = format!(
                                "HTTP/1.1 {status} Test\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                body.len()
                            );
                            let _ = stream.write_all(header.as_bytes());
                            let _ = stream.write_all(&body);
                            let _ = stream.flush();
                        }
                        Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                            std::thread::sleep(Duration::from_millis(5));
                        }
                        Err(_) => break,
                    }
                }
            });
            Self {
                addr,
                stop,
                handle: Some(handle),
            }
        }
    }

    impl Drop for TestHttpServer {
        fn drop(&mut self) {
            self.stop
                .store(true, std::sync::atomic::Ordering::Relaxed);
            let _ = std::net::TcpStream::connect(self.addr);
            if let Some(handle) = self.handle.take() {
                let _ = handle.join();
            }
        }
    }

    #[tokio::test]
    async fn remote_loopback_http_fetch_plans_and_downloads_artifact() {
        let temp = tempfile::tempdir().unwrap();
        let server = TestHttpServer::start(fixtures_root());
        let repository = format!("http://127.0.0.1:{}/staging_v1", server.addr.port());
        let artifact_dir = temp.path().join("artifacts");
        let mut opts = options(
            Channel::Staging,
            PathBuf::from(repository),
            trusted_root("staging"),
            temp.path().join("state"),
        );
        opts.artifact_out = Some(artifact_dir.clone());
        let output = check_update_async(opts).await.unwrap();
        assert_eq!(output["verified"], true);
        assert_eq!(output["channel"], "staging");
        assert_eq!(output["version"], VERSION);
        assert_eq!(output["artifact_verified"], true);
        let staged = PathBuf::from(output["staged_artifact"].as_str().unwrap());
        assert!(staged.starts_with(&artifact_dir));
        assert_eq!(
            sha256_hex(&fs::read(&staged).unwrap()),
            output["artifact"]["sha256"].as_str().unwrap()
        );
    }

    #[test]
    fn remote_url_policy_validates_https_and_loopback_only() {
        let loopback = RepositoryLocation::parse("http://127.0.0.1:8080/repo", Channel::Staging).unwrap();
        assert_eq!(loopback.metadata_base.as_str(), "http://127.0.0.1:8080/repo/staging/metadata/");
        let localhost = RepositoryLocation::parse("http://localhost:8080/repo/", Channel::Staging).unwrap();
        assert!(localhost.metadata_base.as_str().ends_with("/staging/metadata/"));
        assert!(RepositoryLocation::parse("https://example.com/repo", Channel::Staging).is_ok());
        assert!(RepositoryLocation::parse("http://example.com/repo", Channel::Staging).is_err());
        assert!(RepositoryLocation::parse("http://user:secret@127.0.0.1:8080/repo", Channel::Staging).is_err());
        let error = RepositoryLocation::parse("https://example.com/repo?token=TOPSECRET", Channel::Staging)
            .unwrap_err();
        assert!(!format!("{error:#}").contains("TOPSECRET"));
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn state_directory_and_state_files_reject_symlinks() {
        use std::os::unix::fs::symlink;
        let temp = tempfile::tempdir().unwrap();
        let real_state = temp.path().join("real-state");
        fs::create_dir(&real_state).unwrap();
        let link_state = temp.path().join("link-state");
        symlink(&real_state, &link_state).unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            link_state,
        );
        assert!(check_update_async(opts).await.is_err());

        let state_dir = temp.path().join("state");
        fs::create_dir(&state_dir).unwrap();
        let outside = temp.path().join("outside.json");
        fs::write(&outside, b"{}").unwrap();
        symlink(&outside, state_dir.join("timestamp.json")).unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state_dir,
        );
        assert!(check_update_async(opts).await.is_err());
    }

    #[tokio::test]
    async fn update_check_lock_serializes_same_state_and_reuses_after_release() {
        let temp = tempfile::tempdir().unwrap();
        let state_dir = temp.path().join("state");
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state_dir.clone(),
        );
        let absolute = ensure_private_dir(&state_dir).unwrap();
        let held = lock_state_dir(&absolute).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                fs::symlink_metadata(absolute.join(STATE_LOCK_FILE))
                    .unwrap()
                    .permissions()
                    .mode()
                    & 0o077,
                0
            );
        }
        let work = absolute.join(format!(".work-{}", Uuid::new_v4()));
        fs::create_dir(&work).unwrap();
        let sentinel = work.join("sentinel.txt");
        fs::write(&sentinel, b"unchanged").unwrap();
        let other_state = ensure_private_dir(&temp.path().join("other-state")).unwrap();
        let _other_lock = lock_state_dir(&other_state).unwrap();

        let error = check_update_async(opts.clone())
            .await
            .expect_err("contending update check must fail closed");
        assert!(
            format!("{error:#}").contains("Another update check is using this state directory"),
            "unexpected lock error: {error:#}"
        );
        assert_eq!(fs::read(&sentinel).unwrap(), b"unchanged");
        assert!(absolute.join(STATE_LOCK_FILE).is_file());
        assert!(!absolute.join("timestamp.json").exists());

        drop(held);
        let first = check_update_async(opts.clone()).await.unwrap();
        assert_eq!(first["verified"], true);
        assert!(!work.exists());
        assert!(absolute.join("timestamp.json").is_file());
        assert!(absolute.join(STATE_LOCK_FILE).is_file());

        let second = check_update_async(opts).await.unwrap();
        assert_eq!(second["verified"], true);
    }

    #[tokio::test]
    async fn state_lock_rejects_directory_path() {
        let temp = tempfile::tempdir().unwrap();
        let state_dir = temp.path().join("state");
        let absolute = ensure_private_dir(&state_dir).unwrap();
        fs::create_dir(absolute.join(STATE_LOCK_FILE)).unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state_dir,
        );
        let error = check_update_async(opts).await.unwrap_err();
        assert!(
            format!("{error:#}").contains("must be a regular file"),
            "unexpected lock path error: {error:#}"
        );
        assert!(!absolute.join("timestamp.json").exists());
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn state_lock_rejects_symlink_and_permissive_file() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        let temp = tempfile::tempdir().unwrap();
        let state_dir = temp.path().join("state");
        let absolute = ensure_private_dir(&state_dir).unwrap();
        let outside = temp.path().join("outside-sentinel.txt");
        fs::write(&outside, b"outside-unchanged").unwrap();
        symlink(&outside, absolute.join(STATE_LOCK_FILE)).unwrap();
        let opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            state_dir.clone(),
        );
        let error = check_update_async(opts.clone()).await.unwrap_err();
        assert!(
            format!("{error:#}").contains("symbolic link"),
            "unexpected symlink lock error: {error:#}"
        );
        assert_eq!(fs::read(&outside).unwrap(), b"outside-unchanged");
        assert!(fs::symlink_metadata(absolute.join(STATE_LOCK_FILE))
            .unwrap()
            .file_type()
            .is_symlink());
        assert!(!absolute.join("timestamp.json").exists());

        fs::remove_file(absolute.join(STATE_LOCK_FILE)).unwrap();
        let permissive = absolute.join(STATE_LOCK_FILE);
        fs::write(&permissive, b"permissive-sentinel").unwrap();
        fs::set_permissions(&permissive, fs::Permissions::from_mode(0o644)).unwrap();
        let error = check_update_async(opts).await.unwrap_err();
        assert!(
            format!("{error:#}").contains("owner-only (0600)"),
            "unexpected permissive lock error: {error:#}"
        );
        assert_eq!(fs::read(&permissive).unwrap(), b"permissive-sentinel");
        assert!(!absolute.join("timestamp.json").exists());
    }

    #[test]
    fn remote_oci_schema_is_strict_and_channel_scoped() {
        let v1 = json!({
            "schema_version": 1,
            "product": "factorix",
            "version": VERSION,
            "source_commit": COMMIT,
            "platform": "linux/amd64",
            "artifact": {
                "name": format!("FactoriX-{VERSION}-linux-amd64-online.zip"),
                "length": 123,
                "sha256": "a".repeat(64),
            },
            "oci": {
                "reference": format!("factorix/appliance:{VERSION}"),
                "manifest_digest": format!("sha256:{}", "b".repeat(64)),
                "config_identity": format!("sha256:{}", "c".repeat(64)),
            },
            "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
        });
        let legacy = validate_release_metadata_value(&v1, Some(VERSION), Some("linux/amd64"), Some(COMMIT)).unwrap();
        assert!(legacy.remote_oci.is_none());
        let legacy_value = serde_json::to_value(&legacy).unwrap();
        assert!(legacy_value.get("remote_oci").is_none());
        ensure_remote_oci_for_channel(&legacy, Channel::Staging).unwrap();
        ensure_remote_oci_for_channel(&legacy, Channel::Internal).unwrap();

        let remote = json!({
            "repository": REMOTE_REPOSITORY_STAGING,
            "platform": "linux/amd64",
            "manifest_digest": format!("sha256:{}", "d".repeat(64)),
            "config_identity": format!("sha256:{}", "c".repeat(64)),
            "manifest_length": 2048,
        });
        let mut v2 = v1.clone();
        v2["schema_version"] = json!(2);
        v2["remote_oci"] = remote.clone();
        let staged = validate_release_metadata_value(&v2, Some(VERSION), Some("linux/amd64"), Some(COMMIT)).unwrap();
        assert_eq!(staged.remote_oci.as_ref().unwrap().manifest_length, 2048);
        let staged_value = serde_json::to_value(&staged).unwrap();
        assert_eq!(staged_value["remote_oci"], remote);
        ensure_remote_oci_for_channel(&staged, Channel::Staging).unwrap();
        assert!(ensure_remote_oci_for_channel(&staged, Channel::Internal).is_err());

        let mut internal_value = v2.clone();
        internal_value["remote_oci"]["repository"] = json!(REMOTE_REPOSITORY_INTERNAL);
        let internal = validate_release_metadata_value(&internal_value, None, None, None).unwrap();
        ensure_remote_oci_for_channel(&internal, Channel::Internal).unwrap();
        assert!(ensure_remote_oci_for_channel(&internal, Channel::Staging).is_err());

        let mut invalid = 0usize;
        let mut reject = |mutate: &dyn Fn(&mut Value)| {
            let mut candidate = v2.clone();
            mutate(&mut candidate);
            assert!(
                validate_release_metadata_value(&candidate, None, None, None).is_err(),
                "invalid remote OCI metadata accepted: {candidate}"
            );
            invalid += 1;
        };
        for repository in [
            "ghcr.io/other/factorix-appliance",
            "https://ghcr.io/dangtai111325/factorix-appliance",
            "ghcr.io/dangtai111325/factorix-appliance:latest",
            "GHCR.IO/dangtai111325/factorix-appliance",
            "user@ghcr.io/dangtai111325/factorix-appliance",
            "ghcr.io:443/dangtai111325/factorix-appliance",
            "ghcr.io/dangtai111325/factorix-appliance-staging/child",
            "",
        ] {
            reject(&|candidate| candidate["remote_oci"]["repository"] = json!(repository));
        }
        reject(&|candidate| candidate["remote_oci"]["platform"] = json!("windows/amd64"));
        reject(&|candidate| candidate["platform"] = json!("windows/amd64"));
        reject(&|candidate| candidate["remote_oci"]["config_identity"] = json!(format!("sha256:{}", "e".repeat(64))));
        reject(&|candidate| candidate["oci"]["config_identity"] = json!(format!("sha256:{}", "e".repeat(64))));
        reject(&|candidate| candidate["artifact"]["name"] = json!(format!("FactoriX-{VERSION}-linux-amd64-offline.zip")));
        for length in [json!(0), json!(4 * 1024 * 1024u64 + 1), json!(true), json!(false), json!("2048")] {
            reject(&|candidate| candidate["remote_oci"]["manifest_length"] = length.clone());
        }
        for digest in [
            format!("sha256:{}", "D".repeat(64)),
            format!("sha256:{}", "d".repeat(63)),
            "d".repeat(64),
            format!("sha256:{}x", "d".repeat(64)),
        ] {
            reject(&|candidate| candidate["remote_oci"]["manifest_digest"] = json!(digest));
        }
        reject(&|candidate| { candidate["remote_oci"].as_object_mut().unwrap().remove("manifest_length"); });
        reject(&|candidate| candidate["remote_oci"]["extra"] = json!(1));
        reject(&|candidate| candidate["unexpected"] = json!(true));
        reject(&|candidate| candidate["schema_version"] = json!(1));
        reject(&|candidate| candidate["schema_version"] = json!(3));
        reject(&|candidate| { candidate["schema_version"] = json!(2); candidate.as_object_mut().unwrap().remove("remote_oci"); });
        assert_eq!(invalid, 28);
    }

    struct StageMockState {
        identities: VecDeque<String>,
        images: VecDeque<Option<Value>>,
        pull_success: bool,
        calls: Vec<Vec<String>>,
    }

    struct StageMock(Mutex<StageMockState>);

    impl DockerRunner for StageMock {
        fn invoke(&self, args: &[OsString], input: Option<&[u8]>, _: Duration) -> Result<Output> {
            assert!(input.is_none());
            let args: Vec<String> = args.iter().map(|arg| arg.to_string_lossy().into_owned()).collect();
            let mut state = self.0.lock().unwrap();
            state.calls.push(args.clone());
            let words: Vec<&str> = args.iter().map(String::as_str).collect();
            let output = match words.as_slice() {
                ["info", "--format", "{{.ID}}"] => {
                    ensure!(state.identities.len() > 1 || !state.identities.is_empty(), "missing scripted identity");
                    let id = if state.identities.len() > 1 {
                        state.identities.pop_front().unwrap()
                    } else {
                        state.identities.front().cloned().unwrap()
                    };
                    Output { success: true, stdout: id.into_bytes() }
                }
                ["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", _] => {
                    match state.images.pop_front().expect("missing scripted image reply") {
                        Some(value) => Output { success: true, stdout: serde_json::to_vec(&value).unwrap() },
                        None => Output { success: false, stdout: Vec::new() },
                    }
                }
                ["image", "pull", "--platform", "linux/amd64", _] => {
                    Output { success: state.pull_success, stdout: Vec::new() }
                }
                _ => panic!("unexpected Docker invocation: {args:?}"),
            };
            Ok(output)
        }
    }

    fn stage_mock(
        identities: &[&str],
        images: Vec<Option<Value>>,
        pull_success: bool,
    ) -> (Docker, Arc<StageMock>) {
        let mock = Arc::new(StageMock(Mutex::new(StageMockState {
            identities: identities.iter().map(|id| id.to_string()).collect(),
            images: images.into(),
            pull_success,
            calls: Vec::new(),
        })));
        let runner: Arc<dyn DockerRunner + Send + Sync> = mock.clone();
        (Docker::with_mock("daemon-a", runner), mock)
    }

    fn mock_calls(mock: &StageMock) -> Vec<Vec<String>> {
        mock.0.lock().unwrap().calls.clone()
    }

    fn validated_v2_release() -> ReleaseMetadata {
        let config = format!("sha256:{}", "c".repeat(64));
        let value = json!({
            "schema_version": 2,
            "product": "factorix",
            "version": VERSION,
            "source_commit": COMMIT,
            "platform": "linux/amd64",
            "artifact": {
                "name": format!("FactoriX-{VERSION}-linux-amd64-online.zip"),
                "length": 123,
                "sha256": "a".repeat(64),
            },
            "oci": {
                "reference": format!("factorix/appliance:{VERSION}"),
                "manifest_digest": format!("sha256:{}", "b".repeat(64)),
                "config_identity": config,
            },
            "remote_oci": {
                "repository": REMOTE_REPOSITORY_STAGING,
                "platform": "linux/amd64",
                "manifest_digest": format!("sha256:{}", "d".repeat(64)),
                "config_identity": config,
                "manifest_length": 2048,
            },
            "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
        });
        validate_release_metadata_value(&value, Some(VERSION), Some("linux/amd64"), Some(COMMIT)).unwrap()
    }

    fn remote_reference(release: &ReleaseMetadata) -> String {
        let remote = release.remote_oci.as_ref().unwrap();
        format!("{}@{}", remote.repository, remote.manifest_digest)
    }

    fn staged_image(release: &ReleaseMetadata, id: &str, reference: &str) -> Value {
        json!({
            "Os": "linux",
            "Architecture": "amd64",
            "Id": id,
            "RepoDigests": [reference],
            "Config": {"Labels": {
                "com.factorix.product": "FactoriX",
                "org.opencontainers.image.version": release.version,
                "org.opencontainers.image.revision": release.source_commit,
            }},
        })
    }

    #[test]
    fn signed_remote_image_stages_from_cache_with_manifest_or_config_identity() {
        let release = validated_v2_release();
        let remote = release.remote_oci.clone().unwrap();
        let reference = remote_reference(&release);
        for id in [&remote.manifest_digest, &remote.config_identity] {
            let (docker, mock) = stage_mock(
                &["daemon-a", "daemon-a"],
                vec![Some(staged_image(&release, id, &reference))],
                true,
            );
            let staged = stage_remote_image(&docker, &release, &remote).unwrap();
            assert_eq!(staged["reference"], reference);
            assert_eq!(staged["engine_id"], id.as_str());
            assert_eq!(staged["pulled"], false);
            assert_eq!(mock_calls(&mock), vec![
                vec!["info", "--format", "{{.ID}}"],
                vec!["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", reference.as_str()],
                vec!["info", "--format", "{{.ID}}"],
            ]);
        }
    }

    #[test]
    fn signed_remote_image_pulls_exact_digest_on_cache_miss() {
        let release = validated_v2_release();
        let remote = release.remote_oci.clone().unwrap();
        let reference = remote_reference(&release);
        let (docker, mock) = stage_mock(
            &["daemon-a", "daemon-a", "daemon-a", "daemon-a"],
            vec![None, Some(staged_image(&release, &remote.manifest_digest, &reference))],
            true,
        );
        let staged = stage_remote_image(&docker, &release, &remote).unwrap();
        assert_eq!(staged["pulled"], true);
        assert_eq!(staged["engine_id"], remote.manifest_digest.as_str());
        assert_eq!(mock_calls(&mock), vec![
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "pull", "--platform", "linux/amd64", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
        ]);
    }

    #[test]
    fn staged_remote_image_rejects_mismatched_cache_without_pull() {
        let release = validated_v2_release();
        let remote = release.remote_oci.clone().unwrap();
        let reference = remote_reference(&release);
        let base = staged_image(&release, &remote.config_identity, &reference);
        let mut cases: Vec<(&str, Value, &str)> = Vec::new();
        let mut image = base.clone();
        image["Id"] = json!(format!("sha256:{}", "e".repeat(64)));
        cases.push(("wrong-id", image, "identity does not match"));
        image = base.clone();
        image["Os"] = json!("windows");
        cases.push(("wrong-os", image, "not linux/amd64"));
        image = base.clone();
        image["Architecture"] = json!("arm64");
        cases.push(("wrong-arch", image, "not linux/amd64"));
        image = base.clone();
        image["RepoDigests"] = json!([format!("docker.io/{}", &reference["ghcr.io/".len()..])]);
        cases.push(("foreign-repository", image, "exact signed repository digest"));
        image = base.clone();
        image["RepoDigests"] = json!([]);
        cases.push(("missing-digest", image, "exact signed repository digest"));
        image = base.clone();
        image.as_object_mut().unwrap().remove("RepoDigests");
        cases.push(("absent-repo-digests", image, "exact signed repository digest"));
        image = base.clone();
        image["Config"]["Labels"]["com.factorix.product"] = json!("Other");
        cases.push(("wrong-product", image, "labels do not match"));
        image = base.clone();
        image["Config"]["Labels"]["org.opencontainers.image.version"] = json!(VERSION2);
        cases.push(("wrong-version", image, "labels do not match"));
        image = base.clone();
        image["Config"]["Labels"]["org.opencontainers.image.revision"] = json!("f".repeat(40));
        cases.push(("wrong-revision", image, "labels do not match"));
        image = base.clone();
        image["Config"]["Labels"].as_object_mut().unwrap().remove("org.opencontainers.image.version");
        cases.push(("missing-version", image, "labels do not match"));
        image = base;
        image["Config"] = Value::Null;
        cases.push(("missing-config", image, "no configuration labels"));
        for (name, image, expected) in cases {
            let (docker, mock) = stage_mock(&["daemon-a"], vec![Some(image)], true);
            let error = stage_remote_image(&docker, &release, &remote).unwrap_err();
            assert!(format!("{error:#}").contains(expected), "{name}: {error:#}");
            let calls = mock_calls(&mock);
            assert_eq!(calls.len(), 2, "{name}: {calls:?}");
            assert!(calls.iter().all(|call| call[0] != "image" || call[1] != "pull"), "{name}: {calls:?}");
        }
    }

    #[test]
    fn staged_remote_image_rejects_daemon_rebind_at_each_mutation_boundary() {
        let release = validated_v2_release();
        let remote = release.remote_oci.clone().unwrap();
        let reference = remote_reference(&release);
        let good = staged_image(&release, &remote.config_identity, &reference);
        let scenarios: Vec<(&str, Vec<&str>, Vec<Option<Value>>, usize, bool)> = vec![
            ("before-inspect", vec!["daemon-b"], vec![Some(good.clone())], 1, false),
            ("before-pull", vec!["daemon-a", "daemon-b"], vec![None], 3, false),
            ("after-pull", vec!["daemon-a", "daemon-a", "daemon-b"], vec![None, Some(good.clone())], 5, true),
            ("after-final-inspect", vec!["daemon-a", "daemon-a", "daemon-a", "daemon-b"], vec![None, Some(good.clone())], 7, true),
            ("after-cache-inspect", vec!["daemon-a", "daemon-b"], vec![Some(good)], 3, false),
        ];
        for (name, identities, images, calls, pulled) in scenarios {
            let (docker, mock) = stage_mock(&identities, images, true);
            let error = stage_remote_image(&docker, &release, &remote).unwrap_err();
            assert!(format!("{error:#}").contains("daemon identity changed"), "{name}: {error:#}");
            let recorded = mock_calls(&mock);
            assert_eq!(recorded.len(), calls, "{name}: {recorded:?}");
            assert_eq!(recorded.iter().any(|call| call[0] == "image" && call[1] == "pull"), pulled, "{name}: {recorded:?}");
        }
    }

    #[test]
    fn staged_remote_image_rejects_pull_failure_and_absent_or_mismatched_result() {
        let release = validated_v2_release();
        let remote = release.remote_oci.clone().unwrap();
        let reference = remote_reference(&release);
        let good = staged_image(&release, &remote.config_identity, &reference);
        let (docker, mock) = stage_mock(
            &["daemon-a", "daemon-a", "daemon-a", "daemon-a"],
            vec![None, Some(good)],
            false,
        );
        let error = stage_remote_image(&docker, &release, &remote).unwrap_err();
        assert!(format!("{error:#}").contains("Could not download the signed application image"));
        assert_eq!(mock_calls(&mock).len(), 4);

        let (docker, mock) = stage_mock(
            &["daemon-a", "daemon-a", "daemon-a", "daemon-a"],
            vec![None, None],
            true,
        );
        let error = stage_remote_image(&docker, &release, &remote).unwrap_err();
        assert!(format!("{error:#}").contains("not present after pull"));
        assert_eq!(mock_calls(&mock).len(), 7);

        let mut wrong = staged_image(&release, &remote.config_identity, &reference);
        wrong["Id"] = json!(format!("sha256:{}", "e".repeat(64)));
        let (docker, mock) = stage_mock(
            &["daemon-a", "daemon-a", "daemon-a", "daemon-a"],
            vec![None, Some(wrong)],
            true,
        );
        let error = stage_remote_image(&docker, &release, &remote).unwrap_err();
        assert!(format!("{error:#}").contains("identity does not match"));
        let recorded = mock_calls(&mock);
        assert_eq!(recorded.len(), 6);
        assert!(!recorded.iter().any(|call| call[0] == "image" && call[1] == "rm"));
    }

    #[test]
    fn stage_options_require_explicit_forward_comparison_and_channel() {
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("staging_v1"),
            trusted_root("staging"),
            PathBuf::from("private-unused-state"),
        );
        validate_stage_options(&opts).unwrap();
        opts.stage_image = true;
        assert!(format!("{:#}", validate_stage_options(&opts).unwrap_err()).contains("--installed-version"));
        opts.installed_version = Some("0.9.0".into());
        opts.artifact_out = Some(PathBuf::from("unused-artifact"));
        assert!(format!("{:#}", validate_stage_options(&opts).unwrap_err()).contains("cannot be combined"));
        opts.artifact_out = None;
        opts.current_channel = Some(Channel::Internal);
        assert!(format!("{:#}", validate_stage_options(&opts).unwrap_err()).contains("must match --channel"));
        opts.current_channel = Some(Channel::Staging);
        validate_stage_options(&opts).unwrap();
    }

    const FIXTURE_REMOTE_MANIFEST: &str =
        "sha256:491a08eee0b2db99e35fa5e8891d2fa883e8c4cdc6b17718eb08a665829f3366";
    const FIXTURE_CONFIG: &str =
        "sha256:bddac3a8addbe06d5236e0f98dc22dc508bf4aae5398221dc43236ff9767f051";
    const FIXTURE_REPOSITORY: &str = "ghcr.io/dangtai111325/factorix-appliance-staging";

    fn fixture_image(id: &str, reference: &str) -> Value {
        json!({
            "Os": "linux",
            "Architecture": "amd64",
            "Id": id,
            "RepoDigests": [reference],
            "Config": {"Labels": {
                "com.factorix.product": "FactoriX",
                "org.opencontainers.image.version": VERSION,
                "org.opencontainers.image.revision": COMMIT,
            }},
        })
    }

    #[tokio::test]
    async fn public_schema2_fixture_stages_only_after_tuf_provenance_and_newer_check() {
        let reference = format!("{FIXTURE_REPOSITORY}@{FIXTURE_REMOTE_MANIFEST}");
        let (docker, mock) = stage_mock(
            &["daemon-a", "daemon-a"],
            vec![Some(fixture_image(FIXTURE_CONFIG, &reference))],
            false,
        );
        let state = tempfile::tempdir().unwrap();
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("signed_oci_v2"),
            trusted_root("signed-oci-v2"),
            state.path().join("stage-warm"),
        );
        opts.stage_image = true;
        opts.installed_version = Some("0.9.0".into());
        opts.current_channel = Some(Channel::Staging);
        let output = check_update_with_docker(opts, || Ok(docker)).await.unwrap();
        assert_eq!(output["verified"], true);
        assert_eq!(output["version"], VERSION);
        assert_eq!(output["version_relation"], "newer");
        assert_eq!(output["apply_authorized"], false);
        assert_eq!(output["artifact_verified"], false);
        assert!(output.get("staged_artifact").is_none());
        assert_eq!(output["package_provenance_verified"], true);
        assert_eq!(output["package_provenance"]["schema_version"], 1);
        assert_eq!(output["oci"]["config_identity"], FIXTURE_CONFIG);
        assert_eq!(output["remote_oci"]["manifest_digest"], FIXTURE_REMOTE_MANIFEST);
        assert_eq!(output["remote_image_staged"], true);
        assert_eq!(output["staged_image"]["reference"], reference);
        assert_eq!(output["staged_image"]["engine_id"], FIXTURE_CONFIG);
        assert_eq!(output["staged_image"]["pulled"], false);
        assert_eq!(mock_calls(&mock), vec![
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
        ]);

        let (docker, mock) = stage_mock(
            &["daemon-a", "daemon-a", "daemon-a", "daemon-a"],
            vec![None, Some(fixture_image(FIXTURE_REMOTE_MANIFEST, &reference))],
            true,
        );
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("signed_oci_v2"),
            trusted_root("signed-oci-v2"),
            state.path().join("stage-cold"),
        );
        opts.stage_image = true;
        opts.installed_version = Some("0.9.0".into());
        let output = check_update_with_docker(opts, || Ok(docker)).await.unwrap();
        assert_eq!(output["staged_image"]["pulled"], true);
        assert_eq!(output["staged_image"]["engine_id"], FIXTURE_REMOTE_MANIFEST);
        assert_eq!(mock_calls(&mock), vec![
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "pull", "--platform", "linux/amd64", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
            vec!["image", "inspect", "--platform", "linux/amd64", "--format", "{{json .}}", reference.as_str()],
            vec!["info", "--format", "{{.ID}}"],
        ]);

        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("signed_oci_v2"),
            trusted_root("signed-oci-v2"),
            state.path().join("check-only"),
        );
        opts.installed_version = Some("0.9.0".into());
        let output = check_update_with_docker(opts, || -> Result<Docker> {
            panic!("Docker must not open for metadata-only check")
        }).await.unwrap();
        assert!(output.get("remote_image_staged").is_none());
        assert!(output.get("staged_image").is_none());
        assert_eq!(output["package_provenance_verified"], true);
        assert_eq!(output["artifact_verified"], false);
        assert_eq!(output["apply_authorized"], false);
    }

    #[tokio::test]
    async fn tampered_schema2_fixture_rejects_staging_before_opening_docker() {
        let state = tempfile::tempdir().unwrap();
        let (_temp, repo) = temp_repo_copy("signed_oci_v2");
        let release_path = repo.join(
            "staging/targets/releases/1.0.0-beta.1/linux-amd64/7b28b80cf262d214577104f9c4d4dc532769eaa9e5616220ca2c8ba62a2cc81e.release.json",
        );
        let mut bytes = fs::read(&release_path).unwrap();
        let middle = bytes.len() / 2;
        bytes[middle] ^= 0x01;
        fs::write(&release_path, bytes).unwrap();
        let mut opts = options(
            Channel::Staging,
            repo,
            trusted_root("signed-oci-v2"),
            state.path().join("state-tampered"),
        );
        opts.stage_image = true;
        opts.installed_version = Some("0.9.0".into());
        let error = check_update_with_docker(opts, || -> Result<Docker> {
            panic!("Docker must not open for tampered metadata")
        }).await.unwrap_err();
        assert!(!format!("{error:#}").contains("Docker must not open"));
        assert!(state.path().join("state-tampered").exists());
    }

    #[test]
    fn verify_installation_source_returns_only_typed_active_schema2_provenance() {
        let source = verify_installation_source(
            Channel::Staging,
            &fixtures_root().join("signed_oci_v2"),
            trusted_root("signed-oci-v2"),
        )
        .unwrap();
        assert_eq!(source.version, VERSION);
        assert_eq!(source.artifact_name, "FactoriX-1.0.0-beta.1-linux-amd64-online.zip");
        assert_eq!(source.artifact_length, 5044);
        assert_eq!(source.source_commit, COMMIT);
        assert_eq!(source.local_image_reference, format!("factorix/appliance:{VERSION}"));
        assert_eq!(
            source.local_manifest_digest,
            "sha256:5d5d01b54948ec2797eb3ebfefa7dbf0f3171ee0fc6e58f67c2b04c466f7a640"
        );
        assert_eq!(source.local_config_identity, FIXTURE_CONFIG);
        assert_eq!(
            source.package_provenance.artifact_sha256,
            "1412c910c3832c9831ec4731dd99be03941ad113af105f53c12ca0ce370f77bd"
        );
        assert_eq!(source.package_provenance.schema_version, 1);
        for digest in [
            &source.package_provenance.release_metadata_sha256,
            &source.package_provenance.manifest_sha256,
            &source.package_provenance.package_fingerprint,
            &source.package_provenance.compose_sha256,
        ] {
            assert_eq!(digest.len(), 64);
            assert!(digest.bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase()));
        }
        assert_ne!(source.local_manifest_digest, FIXTURE_REMOTE_MANIFEST);

        for (name, fixture, root) in [
            ("legacy-v1", "staging_v1", trusted_root("staging")),
            ("withdrawn", "withdrawn", trusted_root("staging")),
        ] {
            let error = verify_installation_source(
                Channel::Staging,
                &fixtures_root().join(fixture),
                root,
            )
            .unwrap_err();
            assert!(
                format!("{error:#}").contains("no active schema 2 release with package provenance"),
                "{name}: {error:#}"
            );
        }
        assert!(verify_installation_source(
            Channel::Staging,
            &fixtures_root().join("signed_oci_v2"),
            trusted_root("staging"),
        )
        .is_err());
        let error = verify_installation_source(
            Channel::Staging,
            Path::new("https://example.invalid/repo"),
            trusted_root("signed-oci-v2"),
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("existing local metadata directory"));
    }

    #[test]
    fn embedded_public_root_accepts_sentinel_and_strict_public_fixture_only() {
        assert!(embedded_public_root(b"null\n").unwrap().is_none());
        assert!(embedded_public_root(b" \r\nnull\t").unwrap().is_none());
        let bytes = fs::read(trusted_root("signed-oci-v2")).unwrap();
        assert_eq!(embedded_public_root(&bytes).unwrap().unwrap(), bytes.as_slice());

        let private_marker = b"-----BEGIN PRIVATE KEY-----\nPRIVATE-KEY-SENTINEL";
        let error = format!("{:#}", embedded_public_root(private_marker).unwrap_err());
        assert!(error.contains(EMBEDDED_ROOT_INVALID));
        assert!(!error.contains("PRIVATE"));
        let oversized = vec![b' '; MAX_METADATA_BYTES + 1];
        let error = format!("{:#}", embedded_public_root(&oversized).unwrap_err());
        assert!(error.contains("exceeds its size bound"));
        assert!(embedded_public_root(br#"{"signed":{},"signed":{}}"#).is_err());
    }

    #[test]
    fn embedded_public_root_rejects_non_public_or_malformed_shapes_without_echoing_data() {
        let bytes = fs::read(trusted_root("signed-oci-v2")).unwrap();
        let original: Value = parse_json_strict(&bytes, MAX_METADATA_BYTES, "fixture").unwrap();
        let mut cases: Vec<(&str, Value)> = Vec::new();

        let mut value = original.clone();
        value.as_object_mut().unwrap().insert("extra".into(), json!("secret-top-marker"));
        cases.push(("top-extra", value));

        let mut value = original.clone();
        value["signed"].as_object_mut().unwrap().insert("extra".into(), json!(1));
        cases.push(("signed-extra", value));

        let mut value = original.clone();
        value["signed"]["_type"] = json!("targets");
        cases.push(("wrong-type", value));

        let mut value = original.clone();
        value["signed"]["consistent_snapshot"] = json!(false);
        cases.push(("non-consistent", value));

        let mut value = original.clone();
        value["signatures"] = json!([]);
        cases.push(("empty-signatures", value));

        let mut value = original.clone();
        value["signatures"][0]["sig"] = json!("00");
        cases.push(("short-signature", value));

        let mut value = original.clone();
        value["signatures"][0]["sig"] = json!("A".repeat(128));
        cases.push(("uppercase-signature", value));

        let mut value = original.clone();
        value["signatures"][0].as_object_mut().unwrap().insert("extra".into(), json!(true));
        cases.push(("signature-extra", value));

        let mut value = original.clone();
        let first_key = value["signed"]["keys"].as_object().unwrap().keys().next().unwrap().clone();
        value["signed"]["keys"][&first_key]["keyval"]["private"] = json!("secret-private-marker");
        cases.push(("private-keyval", value));

        let mut value = original.clone();
        let first_key = value["signed"]["keys"].as_object().unwrap().keys().next().unwrap().clone();
        value["signed"]["keys"][&first_key]["keytype"] = json!("rsa");
        cases.push(("wrong-keytype", value));

        let mut value = original.clone();
        let first_key = value["signed"]["keys"].as_object().unwrap().keys().next().unwrap().clone();
        value["signed"]["keys"][&first_key]["keyval"]["public"] = json!("short");
        cases.push(("short-public", value));

        let mut value = original.clone();
        value["signed"]["roles"].as_object_mut().unwrap().remove("timestamp");
        cases.push(("missing-role", value));

        let mut value = original.clone();
        let root_id = value["signed"]["roles"]["root"]["keyids"][0].clone();
        value["signed"]["roles"]["root"]["keyids"] = json!([root_id, root_id]);
        value["signed"]["roles"]["root"]["threshold"] = json!(2);
        cases.push(("duplicate-role-keyid", value));

        let mut value = original.clone();
        value["signed"]["roles"]["root"]["threshold"] = json!(0);
        cases.push(("zero-threshold", value));

        let mut value = original.clone();
        value["signed"]["roles"]["root"]["keyids"][0] = json!("0".repeat(64));
        cases.push(("unknown-role-keyid", value));

        for (label, value) in cases {
            let raw = serde_json::to_vec(&value).unwrap();
            let error = format!("{:#}", embedded_public_root(&raw).expect_err(label));
            assert!(error.contains(EMBEDDED_ROOT_INVALID), "{label}: {error}");
            assert!(!error.contains("secret-") && !error.contains("PRIVATE"), "{label}: {error}");
        }
    }

    #[test]
    fn trust_anchor_status_matches_committed_pin_without_granting_authority() {
        let status = trust_anchor_status().unwrap();
        let embedded = embedded_public_root(EMBEDDED_PUBLIC_ROOT).unwrap();
        assert_eq!(status["configured"], embedded.is_some());
        assert_eq!(status["source"], "embedded_build");
        assert_eq!(status["apply_authorized"], false);
        assert_eq!(status.as_object().unwrap().len(), 4);
        match embedded {
            Some(bytes) => assert_eq!(status["root_sha256"], sha256_hex(bytes)),
            None => assert!(status["root_sha256"].is_null()),
        }
    }

    #[test]
    fn embedded_absent_fails_before_repository_loading_and_compiled_fixture_path_is_exact() {
        if EMBEDDED_PUBLIC_ROOT.trim_ascii() == b"null" {
            let error = verify_installation_source(
                Channel::Staging,
                &fixtures_root().join("signed_oci_v2"),
                RootSource::Embedded,
            )
            .unwrap_err();
            assert!(format!("{error:#}").contains("No public OTA root is embedded in this build"));
            let error = verify_installation_media(
                Channel::Staging,
                &fixtures_root().join("signed_oci_v2"),
                Path::new("unused-missing-media.zip"),
            )
            .unwrap_err();
            assert!(format!("{error:#}").contains("No public OTA root is embedded in this build"));
        }
        let fixture = fs::read(trusted_root("signed-oci-v2")).unwrap();
        if EMBEDDED_PUBLIC_ROOT != fixture.as_slice() {
            return;
        }
        let source = verify_installation_source(
            Channel::Staging,
            &fixtures_root().join("signed_oci_v2"),
            RootSource::Embedded,
        )
        .unwrap();
        assert_eq!(source.root_source, "embedded_build");
        assert_eq!(source.version, VERSION);
        assert_eq!(source.artifact_name, "FactoriX-1.0.0-beta.1-linux-amd64-online.zip");
        assert_eq!(source.artifact_length, 5044);
        let error = verify_installation_source(
            Channel::Staging,
            &fixtures_root().join("staging_v1"),
            RootSource::Embedded,
        )
        .unwrap_err();
        assert!(!format!("{error:#}").contains("Docker"));
        eprintln!("synthetic embedded-root fixture verification exercised");
    }

    #[test]
    fn media_exact_verifier_enforces_length_digest_bounds_and_regular_files() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let original = b"synthetic-signer-fixture-media-bytes-0123456789";
        let digest = sha256_hex(original);
        let path = temp.path().join("renamed-download.bin");
        fs::write(&path, original)?;
        verify_media_file_exact(&path, original.len() as u64, &digest)?;

        let mut same_size = original.to_vec();
        same_size[0] ^= 0xff;
        let tampered = temp.path().join("same-size-tamper.bin");
        fs::write(&tampered, &same_size)?;
        let error = format!("{:#}", verify_media_file_exact(&tampered, same_size.len() as u64, &digest).unwrap_err());
        assert!(error.contains("SHA-256"));
        assert!(!error.contains("synthetic-signer"));

        let shorter = temp.path().join("shorter.bin");
        fs::write(&shorter, &original[..original.len() - 1])?;
        assert!(format!("{:#}", verify_media_file_exact(&shorter, original.len() as u64, &digest).unwrap_err()).contains("length"));
        let longer = temp.path().join("longer.bin");
        let mut extended = original.to_vec();
        extended.push(b'x');
        fs::write(&longer, &extended)?;
        assert!(format!("{:#}", verify_media_file_exact(&longer, original.len() as u64, &digest).unwrap_err()).contains("length"));

        assert!(format!("{:#}", verify_media_file_exact(&path, 0, &digest).unwrap_err()).contains("length is invalid"));
        assert!(format!("{:#}", verify_media_file_exact(&path, MAX_ARTIFACT_BYTES + 1, &digest).unwrap_err()).contains("length is invalid"));
        assert!(format!("{:#}", verify_media_file_exact(&path, original.len() as u64, &digest.to_uppercase()).unwrap_err()).contains("digest is invalid"));
        assert!(format!("{:#}", verify_media_file_exact(temp.path(), original.len() as u64, &digest).unwrap_err()).contains("not a regular file"));
        assert!(format!("{:#}", verify_media_file_exact(&temp.path().join("missing.bin"), original.len() as u64, &digest).unwrap_err()).contains("inspect"));

        #[cfg(unix)]
        {
            use std::os::unix::fs::symlink;
            let final_link = temp.path().join("final-link.bin");
            symlink(&path, &final_link)?;
            assert!(format!("{:#}", verify_media_file_exact(&final_link, original.len() as u64, &digest).unwrap_err()).contains("symbolic link"));
            let real = temp.path().join("real-dir");
            fs::create_dir(&real)?;
            fs::write(real.join("media.bin"), original)?;
            let link_dir = temp.path().join("linked-dir");
            symlink(&real, &link_dir)?;
            assert!(format!("{:#}", verify_media_file_exact(&link_dir.join("media.bin"), original.len() as u64, &digest).unwrap_err()).contains("symbolic link"));
        }
        Ok(())
    }
}
