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
use crate::registry::{self, Registry};
use anyhow::{anyhow, bail, ensure, Context, Result};
use fs2::FileExt;
use futures_util::StreamExt;
use regex::Regex;
use semver::Version;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashSet};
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
pub(crate) const UPDATE_BASELINE_FILE: &str = "update-baseline.json";
const MAX_RELEASE_NOTES_CHARS: usize = 8000;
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

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct AppContractDependency {
    alias: String,
    image_id: String,
    manifest_digest: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct AppContract {
    alembic_head: String,
    dependencies: BTreeMap<String, AppContractDependency>,
    release_notes: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct BaselineImage {
    alias: String,
    image_id: String,
    manifest_digest: String,
}

/// Installed release facts enrolled while the signed channel still pointed at
/// the installed release. Bound to the on-disk managed instance and hashes so
/// later release checks cannot drift with the active pointer.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct InstalledBaseline {
    schema_version: u64,
    instance_id: Uuid,
    daemon_id: String,
    project: String,
    installed_version: String,
    source_commit: String,
    alembic_head: String,
    manifest_schema_version: u32,
    images: BTreeMap<String, BaselineImage>,
    compose_sha256: String,
    env_sha256: String,
    manifest_sha256: String,
    package_fingerprint: String,
    artifact_sha256: String,
    release_metadata_sha256: String,
    channel: String,
    root_source: String,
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    app_contract: Option<AppContract>,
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


// --------------------------------------------------------------------------- verified installed baseline and app-only update target

enum VerifiedUpdateOutcome {
    UpToDate(Value),
    Target(VerifiedUpdatePlan),
}

struct VerifiedUpdatePlan {
    target: Value,
    release: ReleaseMetadata,
    remote: RemoteOci,
    release_metadata_sha256: String,
    plan_id: String,
    release_id: String,
}

fn ensure_instance_root(registry: &Registry, instance: Uuid) -> Result<PathBuf> {
    ensure!(!instance.is_nil(), "Invalid installation instance identity");
    let root = registry.instance(instance);
    registry::no_links(&root)?;
    ensure!(root.is_dir(), "Unknown installation instance");
    let _ = registry.read(instance)?;
    Ok(root)
}

fn path_exists_nofollow(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            ensure!(
                !metadata.file_type().is_symlink(),
                "Verified update baseline must not be a symbolic link"
            );
            Ok(true)
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error).context("Could not inspect verified update baseline"),
    }
}

fn update_state_dir(instance_root: &Path, channel: Channel) -> PathBuf {
    instance_root.join(format!("update-state-{}", channel.as_str()))
}

pub(crate) fn verified_update_baseline_path(registry: &Registry, instance: Uuid) -> PathBuf {
    registry.instance(instance).join(UPDATE_BASELINE_FILE)
}

fn update_check_sync(
    channel: Channel,
    repository: &str,
    root_source: RootSource,
    state_dir: &Path,
    installed_version: &str,
    enroll: bool,
) -> Result<ChannelCheck> {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .context("Could not start update verification runtime")?;
    runtime.block_on(verify_channel(
        UpdateCheckOptions {
            channel,
            repository: repository.to_owned(),
            root: root_source,
            state_dir: state_dir.to_path_buf(),
            artifact_out: None,
            stage_image: false,
            installed_version: Some(installed_version.to_owned()),
            current_channel: Some(channel),
        },
        || -> Result<Docker> {
            bail!("Metadata-only verified update check must not open Docker")
        },
        enroll,
    ))
}

fn validate_daemon_identity(value: &str) -> Result<()> {
    ensure!(
        !value.is_empty()
            && value.len() <= 128
            && !value.bytes().any(|byte| byte < 0x20 || byte == 0x7f),
        "Invalid baseline daemon identity"
    );
    Ok(())
}

fn validate_digest_str(value: &str, name: &str) -> Result<()> {
    ensure!(oci_digest_regex().is_match(value), "Invalid {name}");
    Ok(())
}

fn validate_sha256_str(value: &str, name: &str) -> Result<()> {
    ensure!(sha256_regex().is_match(value), "Invalid {name}");
    Ok(())
}

fn validate_baseline_fields(
    baseline: &InstalledBaseline,
    instance: Uuid,
    channel: Channel,
) -> Result<()> {
    ensure!(
        baseline.schema_version == 1,
        "Unsupported verified update baseline schema"
    );
    ensure!(
        !instance.is_nil() && baseline.instance_id == instance,
        "Verified update baseline instance mismatch"
    );
    validate_daemon_identity(&baseline.daemon_id)?;
    ensure!(
        !baseline.project.is_empty()
            && baseline.project.len() <= 255
            && baseline
                .project
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_')),
        "Invalid verified update baseline project"
    );
    parse_strict_version(&baseline.installed_version, "baseline installed_version")?;
    ensure!(
        commit_regex().is_match(&baseline.source_commit),
        "Invalid verified update baseline source_commit"
    );
    validate_alembic_head(
        &Value::String(baseline.alembic_head.clone()),
        "baseline alembic_head",
    )?;
    ensure!(
        baseline.manifest_schema_version == 2,
        "Verified update baseline requires an online schema 2 installation"
    );
    ensure!(
        baseline.channel == channel.as_str(),
        "Verified update baseline channel mismatch"
    );
    ensure!(
        baseline.root_source == "embedded_build",
        "Verified update baseline must use the embedded root"
    );
    for (value, name) in [
        (&baseline.compose_sha256, "baseline compose_sha256"),
        (&baseline.env_sha256, "baseline env_sha256"),
        (&baseline.manifest_sha256, "baseline manifest_sha256"),
        (&baseline.package_fingerprint, "baseline package_fingerprint"),
        (&baseline.artifact_sha256, "baseline artifact_sha256"),
        (&baseline.release_metadata_sha256, "baseline release_metadata_sha256"),
    ] {
        validate_sha256_str(value, name)?;
    }
    ensure!(
        baseline.images.len() == crate::verification::REQUIRED_IMAGES.len(),
        "Verified update baseline must describe app, postgres, rabbitmq and tdengine"
    );
    for name in crate::verification::REQUIRED_IMAGES {
        let image = baseline
            .images
            .get(*name)
            .ok_or_else(|| anyhow!("Verified update baseline is missing image {name}"))?;
        validate_image_alias(&image.alias, "baseline image alias")?;
        validate_digest_str(&image.image_id, "baseline image_id")?;
        validate_digest_str(&image.manifest_digest, "baseline manifest_digest")?;
    }
    Ok(())
}

fn build_installed_baseline_from_source(
    registry: &Registry,
    instance: Uuid,
    channel: Channel,
    source: &VerifiedInstallationSource,
) -> Result<InstalledBaseline> {
    ensure!(
        source.root_source == RootSource::Embedded.label(),
        "Verified update enrollment requires the embedded public root"
    );
    let root = registry.instance(instance);
    registry::no_links(&root)?;
    let installation = registry.read(instance)?;
    ensure!(
        installation.plan.id == instance,
        "Installation identity does not match baseline enrollment"
    );
    let manifest = crate::lifecycle::manifest(&root, &installation)?;
    manifest.validate()?;
    ensure!(
        manifest.schema_version == 2 && manifest.is_online(),
        "Verified update enrollment requires an online schema 2 installation"
    );
    ensure!(
        manifest.version == installation.release_version
            && manifest.version == source.version
            && manifest.source_commit == source.source_commit,
        "Installed release does not match signed source"
    );
    ensure!(
        installation.manifest_sha256 == source.package_provenance.manifest_sha256,
        "Installed release manifest hash does not match signed package provenance"
    );
    ensure!(
        installation.compose_sha256 == source.package_provenance.compose_sha256,
        "Installed Compose hash does not match signed package provenance"
    );
    ensure!(
        installation.plan.package_sha256 == source.package_provenance.package_fingerprint,
        "Installed package fingerprint does not match signed package provenance"
    );
    let app = manifest
        .images
        .get("app")
        .context("Installed manifest has no application image")?;
    ensure!(
        app.alias == source.local_image_reference
            && app.image_id == source.local_config_identity
            && app.manifest_digest.as_deref() == Some(source.local_manifest_digest.as_str()),
        "Installed application image does not match signed local OCI metadata"
    );
    let mut images = BTreeMap::new();
    for name in crate::verification::REQUIRED_IMAGES {
        let image = manifest
            .images
            .get(*name)
            .ok_or_else(|| anyhow!("Installed manifest is missing image {name}"))?;
        let manifest_digest = image
            .manifest_digest
            .clone()
            .context("Online installation image is missing a manifest digest")?;
        images.insert(
            (*name).to_owned(),
            BaselineImage {
                alias: image.alias.clone(),
                image_id: image.image_id.clone(),
                manifest_digest,
            },
        );
    }
    ensure!(
        images.len() == manifest.images.len(),
        "Installed manifest contains unexpected images"
    );
    let baseline = InstalledBaseline {
        schema_version: 1,
        instance_id: instance,
        daemon_id: installation.plan.daemon_id.clone(),
        project: installation.plan.project.clone(),
        installed_version: manifest.version.clone(),
        source_commit: manifest.source_commit.clone(),
        alembic_head: manifest.alembic_head.clone(),
        manifest_schema_version: manifest.schema_version,
        images,
        compose_sha256: installation.compose_sha256.clone(),
        env_sha256: installation.env_sha256.clone(),
        manifest_sha256: installation.manifest_sha256.clone(),
        package_fingerprint: installation.plan.package_sha256.clone(),
        artifact_sha256: source.package_provenance.artifact_sha256.clone(),
        release_metadata_sha256: source.package_provenance.release_metadata_sha256.clone(),
        channel: channel.as_str().to_owned(),
        root_source: RootSource::Embedded.label().to_owned(),
    };
    validate_baseline_fields(&baseline, instance, channel)?;
    Ok(baseline)
}

fn persist_verified_baseline(instance_root: &Path, baseline: &InstalledBaseline) -> Result<()> {
    registry::no_links(instance_root)?;
    registry::write_json(&instance_root.join(UPDATE_BASELINE_FILE), baseline)
        .context("Could not persist verified update baseline")
}

fn read_baseline_record(
    instance: Uuid,
    channel: Channel,
    path: &Path,
) -> Result<InstalledBaseline> {
    let raw = read_bounded_regular(path, MAX_STATE_FILE_BYTES, "verified update baseline")?;
    let value = parse_json_strict(&raw, MAX_STATE_FILE_BYTES, "verified update baseline")?;
    let baseline: InstalledBaseline = serde_json::from_value(value)
        .context("Malformed verified update baseline")?;
    validate_baseline_fields(&baseline, instance, channel)?;
    Ok(baseline)
}

fn load_verified_baseline(
    registry: &Registry,
    docker: &Docker,
    instance: Uuid,
    channel: Channel,
    path: &Path,
) -> Result<InstalledBaseline> {
    let baseline = read_baseline_record(instance, channel, path)?;
    let installation = registry.read(instance)?;
    ensure!(
        installation.plan.id == instance,
        "Installation identity does not match verified update baseline"
    );
    ensure!(
        installation.plan.daemon_id == docker.id && baseline.daemon_id == docker.id,
        "Verified update baseline belongs to another Docker daemon"
    );
    ensure!(
        baseline.project == installation.plan.project,
        "Verified update baseline project mismatch"
    );
    ensure!(
        baseline.installed_version == installation.release_version,
        "Verified update baseline version mismatch"
    );
    ensure!(
        baseline.compose_sha256 == installation.compose_sha256
            && baseline.env_sha256 == installation.env_sha256
            && baseline.manifest_sha256 == installation.manifest_sha256
            && baseline.package_fingerprint == installation.plan.package_sha256,
        "Verified update baseline hashes do not match the managed installation"
    );
    let root = registry.instance(instance);
    let manifest = crate::lifecycle::manifest(&root, &installation)?;
    manifest.validate()?;
    ensure!(
        manifest.schema_version == 2 && manifest.is_online(),
        "Verified update baseline requires an online schema 2 installation"
    );
    ensure!(
        manifest.version == baseline.installed_version
            && manifest.source_commit == baseline.source_commit
            && manifest.alembic_head == baseline.alembic_head,
        "Installed manifest does not match verified update baseline"
    );
    ensure!(
        manifest.images.len() == baseline.images.len(),
        "Installed manifest images do not match verified update baseline"
    );
    for (name, image) in &manifest.images {
        let recorded = baseline
            .images
            .get(name)
            .ok_or_else(|| anyhow!("Verified update baseline is missing image {name}"))?;
        ensure!(
            image.alias == recorded.alias
                && image.image_id == recorded.image_id
                && image.manifest_digest.as_deref() == Some(recorded.manifest_digest.as_str()),
            "Installed manifest image differs from verified update baseline for {name}"
        );
    }
    Ok(baseline)
}

fn no_update_value(
    channel: Channel,
    baseline: &InstalledBaseline,
    release_version: &str,
    relation: &str,
    up_to_date: bool,
) -> Value {
    json!({
        "schema_version": 1,
        "up_to_date": up_to_date,
        "update_available": false,
        "version_relation": relation,
        "plan_id": Value::Null,
        "release_id": Value::Null,
        "channel": channel.as_str(),
        "installed_version": baseline.installed_version,
        "release_version": release_version,
    })
}

fn current_agent_version() -> Result<Version> {
    parse_strict_version(env!("CARGO_PKG_VERSION"), "current agent version")
}

fn validate_compatibility_policy(compatibility: &Compatibility) -> Result<()> {
    ensure!(
        compatibility.minimum_config_schema <= 1,
        "Signed release requires an unsupported configuration schema"
    );
    let minimum_agent =
        parse_strict_version(&compatibility.minimum_agent, "compatibility.minimum_agent")?;
    let current = current_agent_version()?;
    ensure!(
        minimum_agent <= current,
        "Signed release requires a newer agent version"
    );
    Ok(())
}

fn compute_update_plan_id(
    baseline: &InstalledBaseline,
    channel: Channel,
    repository: &str,
    release: &ReleaseMetadata,
    provenance: &PackageProvenance,
    remote: &RemoteOci,
) -> Result<String> {
    let app_contract = release
        .app_contract
        .as_ref()
        .context("Signed release metadata lacks required app_contract")?;
    let mut binding = BTreeMap::<&str, Value>::new();
    binding.insert("binding_version", json!(1));
    binding.insert("baseline", serde_json::to_value(baseline)?);
    binding.insert("channel", json!(channel.as_str()));
    binding.insert("repository", json!(repository));
    binding.insert("release_id", json!(provenance.release_metadata_sha256.clone()));
    binding.insert("release_version", json!(release.version.clone()));
    binding.insert("source_commit", json!(release.source_commit.clone()));
    binding.insert(
        "release_metadata_sha256",
        json!(provenance.release_metadata_sha256.clone()),
    );
    binding.insert("artifact_sha256", json!(release.artifact.sha256.clone()));
    binding.insert("oci", serde_json::to_value(&release.oci)?);
    binding.insert("remote_oci", serde_json::to_value(remote)?);
    binding.insert("compatibility", serde_json::to_value(&release.compatibility)?);
    binding.insert("app_contract", serde_json::to_value(app_contract)?);
    binding.insert(
        "package",
        json!({
            "artifact_sha256": provenance.artifact_sha256.clone(),
            "release_metadata_sha256": provenance.release_metadata_sha256.clone(),
            "manifest_sha256": provenance.manifest_sha256.clone(),
            "package_fingerprint": provenance.package_fingerprint.clone(),
            "compose_sha256": provenance.compose_sha256.clone(),
        }),
    );
    let bytes = serde_json::to_vec(&binding).context("Could not encode update plan binding")?;
    Ok(sha256_hex(&bytes))
}

fn build_update_target(
    baseline: &InstalledBaseline,
    channel: Channel,
    repository: &str,
    release: &ReleaseMetadata,
    provenance: &PackageProvenance,
    remote: &RemoteOci,
) -> Result<Value> {
    ensure!(
        release.schema_version == 2,
        "Verified updates require signed release schema 2"
    );
    ensure!(
        release.platform == PLATFORM_LINUX_AMD64 && remote.platform == PLATFORM_LINUX_AMD64,
        "Verified updates require linux/amd64"
    );
    let expected_repository = match channel {
        Channel::Staging => REMOTE_REPOSITORY_STAGING,
        Channel::Internal => REMOTE_REPOSITORY_INTERNAL,
    };
    ensure!(
        remote.repository == expected_repository,
        "Signed remote OCI repository does not match channel"
    );
    ensure!(
        remote.config_identity == release.oci.config_identity,
        "Signed remote OCI config identity mismatch"
    );
    validate_image_alias(&release.oci.reference, "release oci.reference")?;
    ensure!(
        provenance.artifact_sha256 == release.artifact.sha256,
        "Package provenance artifact digest does not match signed release metadata"
    );
    validate_sha256_str(
        &provenance.release_metadata_sha256,
        "package release_metadata_sha256",
    )?;
    let app_contract = release
        .app_contract
        .as_ref()
        .context("Signed release metadata lacks required app_contract")?;
    validate_compatibility_policy(&release.compatibility)?;
    ensure!(
        app_contract.alembic_head == baseline.alembic_head,
        "Signed release requires a database migration; app-only update is not eligible"
    );
    let mut dependencies = Map::new();
    for name in ["postgres", "rabbitmq", "tdengine"] {
        let signed = app_contract
            .dependencies
            .get(name)
            .ok_or_else(|| anyhow!("Signed app_contract is missing dependency {name}"))?;
        let installed = baseline
            .images
            .get(name)
            .ok_or_else(|| anyhow!("Installed baseline is missing dependency {name}"))?;
        ensure!(
            signed.alias == installed.alias
                && signed.image_id == installed.image_id
                && signed.manifest_digest == installed.manifest_digest,
            "Signed release changes dependency image {name}; app-only update is not eligible"
        );
        dependencies.insert(
            name.to_owned(),
            json!({
                "alias": signed.alias.clone(),
                "image_id": signed.image_id.clone(),
                "manifest_digest": signed.manifest_digest.clone(),
            }),
        );
    }
    let plan_id = compute_update_plan_id(baseline, channel, repository, release, provenance, remote)?;
    let target = json!({
        "schema_version": 1,
        "plan_id": plan_id,
        "release_id": provenance.release_metadata_sha256.clone(),
        "channel": channel.as_str(),
        "remote_repository": remote.repository.clone(),
        "release_version": release.version.clone(),
        "source_commit": release.source_commit.clone(),
        "alembic_head": app_contract.alembic_head.clone(),
        "version_relation": "newer",
        "update_available": true,
        "release_metadata_sha256": provenance.release_metadata_sha256.clone(),
        "compatibility": {
            "minimum_agent": release.compatibility.minimum_agent.clone(),
            "minimum_config_schema": release.compatibility.minimum_config_schema,
        },
        "package": {
            "artifact_sha256": provenance.artifact_sha256.clone(),
            "release_metadata_sha256": provenance.release_metadata_sha256.clone(),
            "manifest_sha256": provenance.manifest_sha256.clone(),
            "package_fingerprint": provenance.package_fingerprint.clone(),
            "compose_sha256": provenance.compose_sha256.clone(),
        },
        "app_image": {
            "alias": release.oci.reference.clone(),
            "reference": release.oci.reference.clone(),
            "engine_id": remote.config_identity.clone(),
            "config_identity": remote.config_identity.clone(),
            "manifest_digest": remote.manifest_digest.clone(),
            "repository": remote.repository.clone(),
            "platform": remote.platform.clone(),
        },
        "dependencies": Value::Object(dependencies),
        "root_source": "embedded_build",
        "release_notes": app_contract.release_notes.clone(),
    });
    Ok(target)
}

fn evaluate_update_from_check(
    result: &Value,
    source: Option<VerifiedInstallationSource>,
    baseline: &InstalledBaseline,
    channel: Channel,
    repository: &str,
) -> Result<VerifiedUpdateOutcome> {
    let action = result
        .get("action")
        .and_then(Value::as_str)
        .ok_or_else(|| anyhow!("Verified update result has no channel action"))?;
    ensure!(
        action == "publish" || action == "promote",
        "Channel is withdrawn or has no active signed release"
    );
    let source = source
        .context("Signed channel has no active schema 2 release with package provenance")?;
    let release_value = result
        .get("release")
        .cloned()
        .context("Verified update result has no release metadata")?;
    let release: ReleaseMetadata =
        serde_json::from_value(release_value).context("Verified update release metadata is invalid")?;
    ensure!(
        release.schema_version == 2,
        "Verified updates require signed release schema 2"
    );
    let remote = release
        .remote_oci
        .clone()
        .context("Verified updates require signed remote OCI metadata")?;
    ensure_remote_oci_for_channel(&release, channel)?;
    ensure!(
        release.version == source.version && release.source_commit == source.source_commit,
        "Verified release metadata does not match signed source"
    );
    ensure!(
        result.get("package_provenance_verified").and_then(Value::as_bool) == Some(true),
        "Verified updates require signed package provenance"
    );
    let provenance = source.package_provenance;
    ensure!(
        provenance.artifact_sha256 == release.artifact.sha256
            && result
                .get("release_metadata_sha256")
                .and_then(Value::as_str)
                == Some(provenance.release_metadata_sha256.as_str()),
        "Signed package provenance does not match verified release metadata"
    );
    let installed = parse_strict_version(&baseline.installed_version, "installed_version")?;
    let target_version = parse_strict_version(&release.version, "version")?;
    match target_version.cmp(&installed) {
        Ordering::Equal => {
            return Ok(VerifiedUpdateOutcome::UpToDate(no_update_value(
                channel,
                baseline,
                &release.version,
                "same",
                true,
            )));
        }
        Ordering::Less => {
            return Ok(VerifiedUpdateOutcome::UpToDate(no_update_value(
                channel,
                baseline,
                &release.version,
                "older",
                true,
            )));
        }
        Ordering::Greater => {}
    }
    let target = build_update_target(baseline, channel, repository, &release, &provenance, &remote)?;
    verify_staged_update_target(&target)?;
    let plan_id = target["plan_id"]
        .as_str()
        .context("Built update target has no plan_id")?
        .to_owned();
    let release_id = target["release_id"]
        .as_str()
        .context("Built update target has no release_id")?
        .to_owned();
    Ok(VerifiedUpdateOutcome::Target(VerifiedUpdatePlan {
        target,
        release,
        remote,
        release_metadata_sha256: provenance.release_metadata_sha256,
        plan_id,
        release_id,
    }))
}

/// Verify signed channel metadata and return a normalized app-only update
/// target. Uses the build's embedded public root and writes only private TUF
/// state + baseline enrollment under the managed instance directory.
pub fn check_verified_update(
    docker: &Docker,
    registry: &Registry,
    instance: Uuid,
    channel: Channel,
    repository: &str,
) -> Result<Value> {
    check_verified_update_with_root(
        docker,
        registry,
        instance,
        channel,
        repository,
        RootSource::Embedded,
    )
}

fn check_verified_update_with_root(
    docker: &Docker,
    registry: &Registry,
    instance: Uuid,
    channel: Channel,
    repository: &str,
    root_source: RootSource,
) -> Result<Value> {
    let instance_root = ensure_instance_root(registry, instance)?;
    let baseline_path = instance_root.join(UPDATE_BASELINE_FILE);
    let state_dir = update_state_dir(&instance_root, channel);
    let existing = if path_exists_nofollow(&baseline_path)? {
        Some(load_verified_baseline(registry, docker, instance, channel, &baseline_path)?)
    } else {
        None
    };
    let version = registry.read(instance)?.release_version;
    let check = update_check_sync(
        channel, repository, root_source, &state_dir, &version, existing.is_none(),
    )?;
    let baseline = match existing {
        Some(baseline) => baseline,
        None => {
            let source = check.installed
                .context("No signed installation source with verified package provenance")?;
            crate::installation::verify_installed_source(docker, registry, instance, &source)?;
            let baseline = build_installed_baseline_from_source(registry, instance, channel, &source)?;
            persist_verified_baseline(&instance_root, &baseline)?;
            baseline
        }
    };
    match evaluate_update_from_check(&check.result, check.active, &baseline, channel, repository)? {
        VerifiedUpdateOutcome::UpToDate(value) => Ok(value),
        VerifiedUpdateOutcome::Target(plan) => Ok(plan.target),
    }
}

/// Revalidate signed metadata, bind the reviewed plan_id/release_id, and pull
/// only the signed application image digest into the local Docker cache.
/// Metadata is revalidated again after the pull; this never stages a ZIP or
/// changes an installation.
pub fn stage_verified_update_app(
    docker: &Docker,
    registry: &Registry,
    instance: Uuid,
    channel: Channel,
    repository: &str,
    expected_plan_id: &str,
    expected_release_id: &str,
) -> Result<Value> {
    stage_verified_update_app_with_root(
        docker,
        registry,
        instance,
        channel,
        repository,
        expected_plan_id,
        expected_release_id,
        RootSource::Embedded,
    )
}

fn stage_verified_update_app_with_root(
    docker: &Docker,
    registry: &Registry,
    instance: Uuid,
    channel: Channel,
    repository: &str,
    expected_plan_id: &str,
    expected_release_id: &str,
    root_source: RootSource,
) -> Result<Value> {
    ensure!(
        is_lowercase_hex(expected_plan_id, 64),
        "Invalid expected update plan_id"
    );
    ensure!(
        is_lowercase_hex(expected_release_id, 64),
        "Invalid expected update release_id"
    );
    let instance_root = ensure_instance_root(registry, instance)?;
    let baseline_path = instance_root.join(UPDATE_BASELINE_FILE);
    ensure!(
        path_exists_nofollow(&baseline_path)?,
        "Verified update baseline is not enrolled"
    );
    let baseline = load_verified_baseline(registry, docker, instance, channel, &baseline_path)?;
    let state_dir = update_state_dir(&instance_root, channel);
    let plan = {
        let ChannelCheck { result, active, .. } = update_check_sync(
            channel,
            repository,
            root_source.clone(),
            &state_dir,
            &baseline.installed_version, false,
        )?;
        match evaluate_update_from_check(&result, active, &baseline, channel, repository)? {
            VerifiedUpdateOutcome::Target(plan) => plan,
            VerifiedUpdateOutcome::UpToDate(_) => {
                bail!("No newer signed release is available to stage")
            }
        }
    };
    ensure!(
        plan.plan_id == expected_plan_id,
        "Update plan changed since review"
    );
    ensure!(
        plan.release_id == expected_release_id,
        "Update release changed since review"
    );
    ensure!(
        plan.release_metadata_sha256 == expected_release_id,
        "Update release metadata changed since review"
    );
    verify_staged_update_target(&plan.target)?;
    let staged = stage_remote_image(docker, &plan.release, &plan.remote)?;
    let engine_id = staged
        .get("engine_id")
        .and_then(Value::as_str)
        .context("Staged image returned no engine identity")?;
    ensure!(
        engine_id == plan.remote.config_identity || engine_id == plan.remote.manifest_digest,
        "Staged image identity does not match signed release metadata"
    );
    let baseline_after =
        load_verified_baseline(registry, docker, instance, channel, &baseline_path)?;
    ensure!(
        baseline_after == baseline,
        "Verified update baseline changed during staging"
    );
    let ChannelCheck { result, active, .. } = update_check_sync(
        channel,
        repository,
        root_source,
        &state_dir,
        &baseline_after.installed_version, false,
    )?;
    let plan_after =
        match evaluate_update_from_check(&result, active, &baseline_after, channel, repository)? {
            VerifiedUpdateOutcome::Target(plan) => plan,
            VerifiedUpdateOutcome::UpToDate(_) => {
                bail!("Signed update target disappeared during staging")
            }
        };
    ensure!(
        plan_after.plan_id == expected_plan_id && plan_after.release_id == expected_release_id,
        "Signed update metadata changed during staging"
    );
    verify_staged_update_target(&plan_after.target)?;
    let mut final_target = plan_after.target;
    final_target["app_image"]["engine_id"] = json!(engine_id);
    verify_staged_update_target(&final_target)?;
    Ok(final_target)
}

/// Promote the enrolled baseline to a committed app-only update. Called by the
/// apply executor only after the target's staged image and managed files were
/// verified committed/healthy; retries are idempotent.
pub(crate) fn promote_verified_update_baseline(
    docker: &Docker,
    registry: &Registry,
    instance: Uuid,
    target: &Value,
) -> Result<()> {
    verify_staged_update_target(target)?;
    let instance_root = ensure_instance_root(registry, instance)?;
    let baseline_path = instance_root.join(UPDATE_BASELINE_FILE);
    ensure!(
        path_exists_nofollow(&baseline_path)?,
        "Verified update baseline is not enrolled"
    );
    let channel = Channel::parse(
        target
            .get("channel")
            .and_then(Value::as_str)
            .context("Staged update target has no channel")?,
    )?;
    let previous = read_baseline_record(instance, channel, &baseline_path)?;
    ensure!(
        previous.daemon_id == docker.id,
        "Verified update baseline belongs to another Docker daemon"
    );
    let previous_version =
        parse_strict_version(&previous.installed_version, "installed_version")?;
    let target_version = parse_strict_version(
        target
            .get("release_version")
            .and_then(Value::as_str)
            .context("Staged update target has no release version")?,
        "release_version",
    )?;
    let target_release_id = target
        .get("release_metadata_sha256")
        .and_then(Value::as_str)
        .context("Staged update target has no release metadata digest")?;
    let target_artifact = target["package"]["artifact_sha256"]
        .as_str()
        .context("Staged update target has no artifact digest")?;
    if target_version == previous_version {
        ensure!(
            previous.release_metadata_sha256 == target_release_id
                && previous.artifact_sha256 == target_artifact,
            "Staged update target differs from the already promoted baseline"
        );
    } else {
        ensure!(
            target_version > previous_version,
            "Staged update target is not newer than the enrolled baseline"
        );
    }
    let installation = registry.read(instance)?;
    ensure!(
        installation.plan.id == instance
            && installation.plan.daemon_id == docker.id
            && installation.plan.project == previous.project,
        "Managed installation identity does not match the enrolled baseline"
    );
    ensure!(
        installation.plan.package_sha256 == target["package"]["package_fingerprint"]
            .as_str()
            .context("Staged update target has no package fingerprint")?,
        "Managed package fingerprint does not match the committed target"
    );
    ensure!(
        installation.compose_sha256 == previous.compose_sha256
            && installation.compose_sha256 == target["package"]["compose_sha256"]
                .as_str()
                .context("Staged update target has no Compose digest")?,
        "Managed Compose changed during app-only update"
    );
    ensure!(
        installation.release_version
            == target
                .get("release_version")
                .and_then(Value::as_str)
                .unwrap_or_default(),
        "Managed installation version does not match committed target"
    );
    let manifest = crate::lifecycle::manifest(&instance_root, &installation)?;
    manifest.validate()?;
    ensure!(
        manifest.schema_version == 2 && manifest.is_online(),
        "Committed update requires an online schema 2 manifest"
    );
    ensure!(
        manifest.version == target["release_version"].as_str().unwrap_or_default()
            && manifest.source_commit == target["source_commit"].as_str().unwrap_or_default()
            && manifest.alembic_head == target["alembic_head"].as_str().unwrap_or_default(),
        "Committed manifest does not match the staged update target"
    );
    ensure!(
        manifest.alembic_head == previous.alembic_head
            && manifest_candidate_dependencies(target, &previous)? == previous.images,
        "Committed manifest does not preserve app-only migration and dependency constraints"
    );
    let app = manifest
        .images
        .get("app")
        .context("Committed manifest has no application image")?;
    let target_app = target
        .get("app_image")
        .and_then(Value::as_object)
        .context("Staged update target has no app_image")?;
    ensure!(
        app.alias == target_app.get("alias").and_then(Value::as_str).unwrap_or_default()
            && app.image_id
                == target_app
                    .get("config_identity")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
            && app.manifest_digest.as_deref()
                == target_app.get("manifest_digest").and_then(Value::as_str),
        "Committed application image does not match the staged update target"
    );
    let dependencies = target
        .get("dependencies")
        .and_then(Value::as_object)
        .context("Staged update target has no dependencies")?;
    for name in ["postgres", "rabbitmq", "tdengine"] {
        let expected = previous
            .images
            .get(name)
            .ok_or_else(|| anyhow!("Enrolled baseline is missing image {name}"))?;
        let signed = dependencies
            .get(name)
            .and_then(Value::as_object)
            .ok_or_else(|| anyhow!("Staged update target is missing dependency {name}"))?;
        ensure!(
            signed.get("alias").and_then(Value::as_str) == Some(expected.alias.as_str())
                && signed.get("image_id").and_then(Value::as_str)
                    == Some(expected.image_id.as_str())
                && signed.get("manifest_digest").and_then(Value::as_str)
                    == Some(expected.manifest_digest.as_str()),
            "Staged update target dependency {name} does not match the enrolled baseline"
        );
        let observed = manifest
            .images
            .get(name)
            .ok_or_else(|| anyhow!("Committed manifest is missing dependency {name}"))?;
        ensure!(
            observed.alias == expected.alias
                && observed.image_id == expected.image_id
                && observed.manifest_digest.as_deref() == Some(expected.manifest_digest.as_str()),
            "Committed manifest dependency {name} changed during app-only update"
        );
    }
    let observed_baseline = crate::installation::inspect_update_baseline(docker, registry, instance)?;
    ensure!(
        observed_baseline
            .get("release_version")
            .and_then(Value::as_str)
            == Some(manifest.version.as_str())
            && observed_baseline
                .get("source_commit")
                .and_then(Value::as_str)
                == Some(manifest.source_commit.as_str()),
        "Observed installed baseline does not match the committed target"
    );
    for (name, expected) in &previous.images {
        let observed_id = observed_baseline
            .get("services")
            .and_then(|services| services.get(name.as_str()))
            .and_then(|service| service.get("image_id"))
            .and_then(Value::as_str)
            .ok_or_else(|| anyhow!("Observed installation has no image identity for {name}"))?;
        let wanted = manifest
            .images
            .get(name)
            .ok_or_else(|| anyhow!("Committed manifest has no image for {name}"))?;
        ensure!(
            wanted.matches_engine_id(observed_id),
            "Observed container image differs from committed manifest for {name}"
        );
        if name != "app" {
            ensure!(
                observed_id == expected.image_id
                    || observed_id == expected.manifest_digest
                    || wanted.matches_engine_id(observed_id),
                "Observed dependency image differs from enrolled baseline for {name}"
            );
        }
    }
    let mut images = BTreeMap::new();
    for name in crate::verification::REQUIRED_IMAGES {
        let image = manifest
            .images
            .get(*name)
            .ok_or_else(|| anyhow!("Committed manifest is missing image {name}"))?;
        let manifest_digest = image
            .manifest_digest
            .clone()
            .context("Online committed image is missing a manifest digest")?;
        images.insert(
            (*name).to_owned(),
            BaselineImage {
                alias: image.alias.clone(),
                image_id: image.image_id.clone(),
                manifest_digest,
            },
        );
    }
    let promoted = InstalledBaseline {
        schema_version: 1,
        instance_id: instance,
        daemon_id: installation.plan.daemon_id.clone(),
        project: installation.plan.project.clone(),
        installed_version: manifest.version.clone(),
        source_commit: manifest.source_commit.clone(),
        alembic_head: manifest.alembic_head.clone(),
        manifest_schema_version: manifest.schema_version,
        images,
        compose_sha256: installation.compose_sha256.clone(),
        env_sha256: installation.env_sha256.clone(),
        manifest_sha256: installation.manifest_sha256.clone(),
        package_fingerprint: installation.plan.package_sha256.clone(),
        artifact_sha256: target_artifact.to_owned(),
        release_metadata_sha256: target_release_id.to_owned(),
        channel: channel.as_str().to_owned(),
        root_source: "embedded_build".to_owned(),
    };
    validate_baseline_fields(&promoted, instance, channel)?;
    if previous == promoted {
        return Ok(());
    }
    ensure!(
        previous.release_metadata_sha256 != promoted.release_metadata_sha256
            || previous.artifact_sha256 != promoted.artifact_sha256
            || previous.installed_version != promoted.installed_version,
        "Verified update baseline changed unexpectedly during promotion"
    );
    persist_verified_baseline(&instance_root, &promoted)
}

fn manifest_candidate_dependencies(
    target: &Value,
    previous: &InstalledBaseline,
) -> Result<BTreeMap<String, BaselineImage>> {
    let dependencies = target
        .get("dependencies")
        .and_then(Value::as_object)
        .context("Staged update target has no dependencies")?;
    let mut images = previous.images.clone();
    for name in ["postgres", "rabbitmq", "tdengine"] {
        let signed = dependencies
            .get(name)
            .and_then(Value::as_object)
            .ok_or_else(|| anyhow!("Staged update target is missing dependency {name}"))?;
        let alias = signed
            .get("alias")
            .and_then(Value::as_str)
            .context("Staged update target dependency has no alias")?;
        let image_id = signed
            .get("image_id")
            .and_then(Value::as_str)
            .context("Staged update target dependency has no image_id")?;
        let manifest_digest = signed
            .get("manifest_digest")
            .and_then(Value::as_str)
            .context("Staged update target dependency has no manifest_digest")?;
        images.insert(
            name.to_owned(),
            BaselineImage {
                alias: alias.to_owned(),
                image_id: image_id.to_owned(),
                manifest_digest: manifest_digest.to_owned(),
            },
        );
    }
    Ok(images)
}

fn remove_owned_tree(path: &Path, label: &str) -> Result<()> {
    registry::no_links(path)?;
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("Could not inspect {label}"))?;
    ensure!(
        !metadata.file_type().is_symlink() && metadata.is_dir(),
        "{label} must be a real directory"
    );
    for entry in fs::read_dir(path).with_context(|| format!("Could not read {label}"))? {
        let entry = entry.with_context(|| format!("Could not read {label} entry"))?;
        let entry_path = entry.path();
        let name = entry
            .file_name()
            .into_string()
            .map_err(|_| anyhow!("{label} contains a non-UTF-8 entry"))?;
        let meta = fs::symlink_metadata(&entry_path)?;
        ensure!(
            !meta.file_type().is_symlink(),
            "{label} contains a symbolic link"
        );
        if meta.is_file()
            && (name == STATE_LOCK_FILE || is_safe_state_filename(&name))
        {
            fs::remove_file(&entry_path)
                .with_context(|| format!("Could not remove {label} file {name}"))?;
        } else if meta.is_dir()
            && (name.starts_with(".work-") || name.starts_with(".tmp-"))
            && !meta.file_type().is_symlink()
        {
            for nested in fs::read_dir(&entry_path)? {
                let nested = nested?;
                let nested_path = nested.path();
                let nested_name = nested
                    .file_name()
                    .into_string()
                    .map_err(|_| anyhow!("{label} contains a non-UTF-8 entry"))?;
                let nested_meta = fs::symlink_metadata(&nested_path)?;
                ensure!(
                    !nested_meta.file_type().is_symlink()
                        && nested_meta.is_file()
                        && is_safe_state_filename(&nested_name),
                    "{label} contains an unexpected entry"
                );
                fs::remove_file(&nested_path)
                    .with_context(|| format!("Could not remove temporary {label} file"))?;
            }
            fs::remove_dir(&entry_path)
                .with_context(|| format!("Could not remove temporary {label} directory"))?;
        } else {
            bail!("{label} contains an unexpected entry {name}");
        }
    }
    fs::remove_dir(path).with_context(|| format!("Could not remove {label}"))
}

/// Remove only this module's authenticated, fixed-name update state under an
/// instance root (baseline file and known channel TUF state directories).
pub(crate) fn remove_update_state(root: &Path) -> Result<()> {
    registry::no_links(root)?;
    let metadata = fs::symlink_metadata(root)?;
    ensure!(
        !metadata.file_type().is_symlink() && metadata.is_dir(),
        "Instance root must be a real directory"
    );
    let baseline = root.join(UPDATE_BASELINE_FILE);
    match fs::symlink_metadata(&baseline) {
        Ok(meta) => {
            ensure!(
                !meta.file_type().is_symlink() && meta.is_file(),
                "Verified update baseline must be a regular file"
            );
            fs::remove_file(&baseline).context("Could not remove verified update baseline")?;
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(error).context("Could not inspect verified update baseline"),
    }
    for name in ["update-state-staging", "update-state-internal"] {
        let dir = root.join(name);
        match fs::symlink_metadata(&dir) {
            Ok(_) => remove_owned_tree(&dir, name)?,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error).context("Could not inspect update state directory"),
        }
    }
    Ok(())
}

/// Strictly validate a normalized update target for the apply executor.
pub(crate) fn verify_staged_update_target(target: &Value) -> Result<()> {
    let object = expect_object_with_optional(
        target,
        &[
            "schema_version",
            "plan_id",
            "release_id",
            "channel",
            "remote_repository",
            "release_version",
            "source_commit",
            "alembic_head",
            "version_relation",
            "release_metadata_sha256",
            "compatibility",
            "package",
            "app_image",
            "dependencies",
            "root_source",
        ],
        &["release_notes", "update_available"],
        "staged update target",
    )?;
    let schema_version = expect_int(
        object.get("schema_version").expect("validated field"),
        "schema_version",
        1,
        1,
    )?;
    ensure!(
        schema_version == 1,
        "Unsupported staged update target schema"
    );
    let _plan_id = expect_str(
        object.get("plan_id").expect("validated field"),
        "plan_id",
        64,
        Some(sha256_regex()),
    )?;
    let release_id = expect_str(
        object.get("release_id").expect("validated field"),
        "release_id",
        64,
        Some(sha256_regex()),
    )?;
    let release_metadata_sha256 = expect_str(
        object.get("release_metadata_sha256").expect("validated field"),
        "release_metadata_sha256",
        64,
        Some(sha256_regex()),
    )?;
    ensure!(
        release_id == release_metadata_sha256,
        "Staged update target release_id does not match release_metadata_sha256"
    );
    let channel = Channel::parse(&expect_str(
        object.get("channel").expect("validated field"),
        "channel",
        32,
        None,
    )?)?;
    let expected_repository = match channel {
        Channel::Staging => REMOTE_REPOSITORY_STAGING,
        Channel::Internal => REMOTE_REPOSITORY_INTERNAL,
    };
    let remote_repository = expect_str(
        object
            .get("remote_repository")
            .expect("validated field"),
        "remote_repository",
        256,
        None,
    )?;
    ensure!(
        remote_repository == expected_repository,
        "Staged update target repository does not match channel"
    );
    expect_version(
        object.get("release_version").expect("validated field"),
        "release_version",
    )?;
    expect_str(
        object.get("source_commit").expect("validated field"),
        "source_commit",
        40,
        Some(commit_regex()),
    )?;
    validate_alembic_head(
        object.get("alembic_head").expect("validated field"),
        "alembic_head",
    )?;
    ensure!(
        expect_str(
            object.get("version_relation").expect("validated field"),
            "version_relation",
            16,
            None,
        )? == "newer",
        "Staged update target is not a forward update"
    );
    if let Some(raw) = object.get("update_available") {
        ensure!(
            raw.as_bool() == Some(true),
            "Staged update target update_available must be true"
        );
    }
    if let Some(raw) = object.get("release_notes") {
        if !raw.is_null() {
            let notes = raw
                .as_str()
                .ok_or_else(|| anyhow!("Invalid release_notes"))?;
            ensure!(
                notes.len() <= MAX_RELEASE_NOTES_CHARS,
                "Invalid release_notes"
            );
        }
    }
    let compatibility = validate_compatibility_value(
        object.get("compatibility").expect("validated field"),
    )?;
    validate_compatibility_policy(&compatibility)?;
    let package = expect_object(
        object.get("package").expect("validated field"),
        &[
            "artifact_sha256",
            "release_metadata_sha256",
            "manifest_sha256",
            "package_fingerprint",
            "compose_sha256",
        ],
        "staged update target package",
    )?;
    for field in [
        "artifact_sha256",
        "release_metadata_sha256",
        "manifest_sha256",
        "package_fingerprint",
        "compose_sha256",
    ] {
        expect_str(
            package.get(field).expect("validated field"),
            field,
            64,
            Some(sha256_regex()),
        )?;
    }
    ensure!(
        package
            .get("release_metadata_sha256")
            .and_then(Value::as_str)
            == Some(release_metadata_sha256.as_str()),
        "Staged update target package metadata digest mismatch"
    );
    let app = expect_object(
        object.get("app_image").expect("validated field"),
        &[
            "alias",
            "reference",
            "engine_id",
            "config_identity",
            "manifest_digest",
            "repository",
            "platform",
        ],
        "staged update target app_image",
    )?;
    let alias = expect_str(
        app.get("alias").expect("validated field"),
        "app_image.alias",
        255,
        None,
    )?;
    validate_image_alias(&alias, "app_image.alias")?;
    let reference = expect_str(
        app.get("reference").expect("validated field"),
        "app_image.reference",
        255,
        None,
    )?;
    validate_image_alias(&reference, "app_image.reference")?;
    ensure!(
        reference == alias,
        "Staged update target app_image reference differs from alias"
    );
    let engine_id = validate_oci_digest(
        app.get("engine_id").expect("validated field"),
        "app_image.engine_id",
    )?;
    let config_identity = validate_oci_digest(
        app.get("config_identity").expect("validated field"),
        "app_image.config_identity",
    )?;
    let manifest_digest = validate_oci_digest(
        app.get("manifest_digest").expect("validated field"),
        "app_image.manifest_digest",
    )?;
    ensure!(
        engine_id == config_identity || engine_id == manifest_digest,
        "Staged update target app_image engine_id does not match config or manifest digest"
    );
    let repository = expect_str(
        app.get("repository").expect("validated field"),
        "app_image.repository",
        256,
        None,
    )?;
    ensure!(
        repository == expected_repository,
        "Staged update target app_image repository mismatch"
    );
    ensure!(
        expect_str(
            app.get("platform").expect("validated field"),
            "app_image.platform",
            32,
            None,
        )? == PLATFORM_LINUX_AMD64,
        "Staged update target app_image platform mismatch"
    );
    let dependencies = expect_object(
        object.get("dependencies").expect("validated field"),
        &["postgres", "rabbitmq", "tdengine"],
        "staged update target dependencies",
    )?;
    let mut aliases = BTreeSet::new();
    let mut digests = BTreeSet::new();
    for name in ["postgres", "rabbitmq", "tdengine"] {
        let dependency = expect_object(
            dependencies.get(name).expect("validated field"),
            &["alias", "image_id", "manifest_digest"],
            "staged update target dependency",
        )?;
        let alias = expect_str(
            dependency.get("alias").expect("validated field"),
            "dependency.alias",
            255,
            None,
        )?;
        validate_image_alias(&alias, "dependency.alias")?;
        let image_id = validate_oci_digest(
            dependency.get("image_id").expect("validated field"),
            "dependency.image_id",
        )?;
        let manifest_digest = validate_oci_digest(
            dependency.get("manifest_digest").expect("validated field"),
            "dependency.manifest_digest",
        )?;
        ensure!(
            aliases.insert(alias),
            "Staged update target repeats a dependency image alias"
        );
        ensure!(
            digests.insert(image_id),
            "Staged update target repeats a dependency image ID"
        );
        ensure!(
            digests.insert(manifest_digest),
            "Staged update target repeats a dependency manifest digest"
        );
    }
    ensure!(
        expect_str(
            object.get("root_source").expect("validated field"),
            "root_source",
            32,
            None,
        )? == "embedded_build",
        "Staged update target requires embedded_build root semantics"
    );
    Ok(())
}

struct SignedRelease {
    release: ReleaseMetadata,
    release_metadata_sha256: String,
    artifact_target_path: String,
    package_provenance: Option<PackageProvenance>,
    verified_source: Option<VerifiedInstallationSource>,
}

// Both the installed and current release must be bound by the same fresh TUF
// targets. Only the active one may become an update candidate.
async fn read_signed_release(
    repository: &Repository,
    channel: Channel,
    root_source: &'static str,
    version: &str,
    source_commit: Option<&str>,
) -> Result<SignedRelease> {
    let expected_release_target = release_target_path(version, PLATFORM_LINUX_AMD64)?;
    let release_bytes =
        read_metadata_target(repository, &expected_release_target, "release metadata")
            .await?;
    let release_value =
        parse_json_strict(&release_bytes, MAX_METADATA_BYTES, "release metadata")?;
    let release = validate_release_metadata_value(
        &release_value,
        Some(version),
        Some(PLATFORM_LINUX_AMD64),
        source_commit,
    )?;
    ensure_remote_oci_for_channel(&release, channel)?;
    let release_metadata_sha256 = sha256_hex(&release_bytes);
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
        .ok_or_else(|| anyhow!("Release references missing artifact target"))?;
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
        repository,
        &provenance_path,
        &release,
        &release_metadata_sha256,
    )
    .await?;
    let verified_source = if release.remote_oci.is_some() {
        package_provenance.as_ref().map(|provenance| VerifiedInstallationSource {
            version: release.version.clone(),
            source_commit: release.source_commit.clone(),
            local_image_reference: release.oci.reference.clone(),
            local_manifest_digest: release.oci.manifest_digest.clone(),
            local_config_identity: release.oci.config_identity.clone(),
            package_provenance: provenance.clone(),
            root_source,
            artifact_name: release.artifact.name.clone(),
            artifact_length: release.artifact.length,
        })
    } else {
        None
    };
    Ok(SignedRelease {
        release, release_metadata_sha256, artifact_target_path,
        package_provenance, verified_source,
    })
}

struct ChannelCheck {
    result: Value,
    active: Option<VerifiedInstallationSource>,
    installed: Option<VerifiedInstallationSource>,
}

async fn check_update_internal<F>(
    options: UpdateCheckOptions,
    open_docker: F,
) -> Result<(Value, Option<VerifiedInstallationSource>)>
where
    F: FnOnce() -> Result<Docker>,
{
    let check = verify_channel(options, open_docker, false).await?;
    Ok((check.result, check.active))
}

async fn verify_channel<F>(
    options: UpdateCheckOptions,
    open_docker: F,
    enroll: bool,
) -> Result<ChannelCheck>
where
    F: FnOnce() -> Result<Docker>,
{
    let mut installed = None;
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
            let SignedRelease {
                release, release_metadata_sha256, artifact_target_path,
                package_provenance, verified_source,
            } = read_signed_release(
                &repository, options.channel, options.root.label(), &version, Some(&source_commit),
            ).await?;
            ensure!(
                pointer.artifact.as_ref() == Some(&release.artifact)
                    && pointer.oci.as_ref() == Some(&release.oci)
                    && pointer.compatibility.as_ref() == Some(&release.compatibility)
                    && pointer.release_metadata_sha256.as_deref()
                        == Some(release_metadata_sha256.as_str()),
                "Channel pointer does not match its bound release metadata"
            );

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
            if enroll {
                let local = options.installed_version.as_deref().context("Missing installed version")?;
                installed = match version_relation {
                    "same" => verified_source.clone(),
                    "newer" => read_signed_release(
                        &repository, options.channel, options.root.label(), local, None,
                    ).await.context("Cannot verify the installed release in signed history")?.verified_source,
                    _ => bail!("Cannot enroll from a channel older than the installation"),
                };
            }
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
    Ok(ChannelCheck { result, active: verified_source, installed })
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
    expect_object_with_optional(value, required, &[], label)
}

fn expect_object_with_optional<'a>(
    value: &'a Value,
    required: &[&str],
    optional: &[&str],
    label: &str,
) -> Result<&'a Map<String, Value>> {
    let object = value
        .as_object()
        .ok_or_else(|| anyhow!("{label} must be an object"))?;
    let allowed: BTreeSet<&str> = required
        .iter()
        .chain(optional.iter())
        .copied()
        .collect();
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

fn validate_image_alias(alias: &str, label: &str) -> Result<()> {
    ensure!(
        !alias.is_empty() && alias.len() <= 255,
        "{label} has an invalid image tag"
    );
    ensure!(
        !alias.contains('@') && !alias.chars().any(|c| c.is_whitespace() || c.is_control()),
        "{label} has an invalid image tag"
    );
    let (repository, tag) = alias
        .rsplit_once(':')
        .ok_or_else(|| anyhow!("{label} must include a tag"))?;
    ensure!(
        !repository.is_empty()
            && repository.len() <= 200
            && repository.bytes().all(|b| {
                b.is_ascii_lowercase() || b.is_ascii_digit() || b"._/-".contains(&b)
            })
            && !repository.starts_with('/')
            && !repository.ends_with('/')
            && !repository.contains("//"),
        "{label} has an invalid image repository"
    );
    ensure!(
        !tag.is_empty()
            && tag.len() <= 128
            && tag
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
            && !tag.starts_with('-'),
        "{label} has an invalid image tag"
    );
    Ok(())
}

fn validate_alembic_head(value: &Value, name: &str) -> Result<String> {
    let text = expect_str(value, name, 120, None)?;
    ensure!(
        text.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'),
        "Invalid {name}"
    );
    Ok(text)
}

fn validate_oci_digest(value: &Value, name: &str) -> Result<String> {
    expect_str(value, name, 71, Some(oci_digest_regex()))
}

fn validate_app_contract_value(value: &Value) -> Result<AppContract> {
    let object = expect_object(
        value,
        &["alembic_head", "dependencies", "release_notes"],
        "app_contract",
    )?;
    let alembic_head = validate_alembic_head(
        object.get("alembic_head").expect("validated field"),
        "app_contract.alembic_head",
    )?;
    let release_notes = object
        .get("release_notes")
        .and_then(Value::as_str)
        .ok_or_else(|| anyhow!("Invalid app_contract.release_notes"))?;
    ensure!(
        release_notes.len() <= MAX_RELEASE_NOTES_CHARS,
        "Invalid app_contract.release_notes"
    );
    let deps = expect_object(
        object.get("dependencies").expect("validated field"),
        &["postgres", "rabbitmq", "tdengine"],
        "app_contract.dependencies",
    )?;
    let mut dependencies = BTreeMap::new();
    let mut aliases = BTreeSet::new();
    let mut images = BTreeSet::new();
    for name in ["postgres", "rabbitmq", "tdengine"] {
        let entry = expect_object(
            deps.get(name).expect("validated field"),
            &["alias", "image_id", "manifest_digest"],
            "app_contract dependency",
        )?;
        let alias = expect_str(
            entry.get("alias").expect("validated field"),
            "dependency.alias",
            255,
            None,
        )?;
        validate_image_alias(&alias, "app_contract dependency")?;
        let image_id = validate_oci_digest(
            entry.get("image_id").expect("validated field"),
            "dependency.image_id",
        )?;
        let manifest_digest = validate_oci_digest(
            entry.get("manifest_digest").expect("validated field"),
            "dependency.manifest_digest",
        )?;
        ensure!(
            aliases.insert(alias.clone()),
            "app_contract repeats a dependency image alias"
        );
        ensure!(
            images.insert(image_id.clone()),
            "app_contract repeats a dependency image ID"
        );
        ensure!(
            images.insert(manifest_digest.clone()),
            "app_contract repeats a dependency manifest digest"
        );
        dependencies.insert(
            name.to_owned(),
            AppContractDependency {
                alias,
                image_id,
                manifest_digest,
            },
        );
    }
    Ok(AppContract {
        alembic_head,
        dependencies,
        release_notes: release_notes.to_owned(),
    })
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
    let optional: &[&str] = if schema_version == 2 {
        &["app_contract"]
    } else {
        &[]
    };
    let object = expect_object_with_optional(value, required, optional, "release metadata")?;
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
    let app_contract = if schema_version == 2 {
        object
            .get("app_contract")
            .map(validate_app_contract_value)
            .transpose()?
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
        app_contract,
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

        let private_marker = concat!("-----BEGIN ", "PRIVATE KEY-----\nPRIVATE-KEY-SENTINEL").as_bytes();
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

    // ------------------------------------------------------------------ verified update target tests

    struct NoDocker;

    impl DockerRunner for NoDocker {
        fn invoke(
            &self,
            _args: &[OsString],
            _input: Option<&[u8]>,
            _timeout: Duration,
        ) -> Result<Output> {
            panic!("metadata/baseline verification must not invoke Docker");
        }
    }

    struct SyntheticInstance {
        _dir: tempfile::TempDir,
        registry: Registry,
        id: Uuid,
        root: PathBuf,
        installation: crate::registry::Installation,
        manifest: crate::verification::Manifest,
        source: VerifiedInstallationSource,
        baseline: InstalledBaseline,
    }

    fn synthetic_instance(version: &str, alembic_head: &str) -> Result<SyntheticInstance> {
        let dir = tempfile::tempdir()?;
        let registry = Registry {
            root: dir.path().join("managed"),
        };
        registry.init()?;
        let id = Uuid::parse_str("11111111-1111-4111-8111-111111111111")?;
        let plan = crate::configuration::Plan {
            id,
            project: format!("factorix-{}", id.simple()),
            settings: crate::configuration::Settings::default(),
            http_bind: "127.0.0.1".into(),
            https_bind: "127.0.0.1".into(),
            http_port: 8080,
            https_port: 8443,
            url: "http://127.0.0.1:8080".into(),
            subnet: "172.26.1.0/24".parse()?,
            daemon_id: "fixture-daemon".into(),
            package_sha256: "e".repeat(64),
        };
        let root = registry.instance(id);
        crate::host::secure_dir(&root)?;
        registry::write(&root.join("compose.yaml"), b"name: fixture\n")?;
        let mut env = BTreeMap::new();
        env.insert("FX_PROJECT_NAME".into(), plan.project.clone());
        env.insert("FX_APP_SECRET_FILES".into(), "1".into());
        for (key, value) in [
            ("FACTORIX_DATABASE_URL", "synthetic-app-secret-db-url"),
            ("FACTORIX_RABBITMQ_URL", "synthetic-app-secret-mq-url"),
            ("FACTORIX_TDENGINE_DSN", "synthetic-app-secret-td-dsn"),
            ("FACTORIX_DATA_KEY", "synthetic-app-secret-data-key"),
            ("FACTORIX_BOOTSTRAP_TOKEN", "synthetic-app-secret-bootstrap"),
        ] {
            env.insert(key.into(), value.into());
        }
        let body: String = env.iter().map(|(k, v)| format!("{k}={v}\n")).collect();
        registry::write(&root.join("installation.env"), body.as_bytes())?;
        crate::provisioning::write_runtime_secret_files(&root, &env)?;
        let mut images = BTreeMap::new();
        for (name, alias, id_hex, digest_hex) in [
            ("app", format!("factorix/appliance:{version}"), "a", "9"),
            ("postgres", "factorix/postgres:17".into(), "b", "8"),
            ("rabbitmq", "factorix/rabbitmq:4".into(), "c", "7"),
            ("tdengine", "factorix/tdengine:3".into(), "d", "6"),
        ] {
            images.insert(
                name.to_owned(),
                crate::verification::Image {
                    alias,
                    image_id: format!("sha256:{}", id_hex.repeat(64)),
                    manifest_digest: Some(format!("sha256:{}", digest_hex.repeat(64))),
                },
            );
        }
        let manifest = crate::verification::Manifest {
            schema_version: 2,
            version: version.to_owned(),
            source_commit: COMMIT.to_owned(),
            alembic_head: alembic_head.to_owned(),
            images,
            capabilities: Default::default(),
        };
        manifest.validate()?;
        registry::write_json(&root.join("release-manifest.json"), &manifest)?;
        let installation = crate::registry::Installation {
            schema_version: 1,
            plan,
            release_version: version.to_owned(),
            state: "AWAITING_FIRST_RUN".into(),
            compose_sha256: crate::verification::hash(&root.join("compose.yaml"))?,
            env_sha256: crate::verification::hash(&root.join("installation.env"))?,
            manifest_sha256: crate::verification::hash(&root.join("release-manifest.json"))?,
        };
        registry::write_json(&root.join("installation.json"), &installation)?;
        let app = manifest.images.get("app").expect("app image");
        let source = VerifiedInstallationSource {
            version: version.to_owned(),
            source_commit: COMMIT.to_owned(),
            local_image_reference: app.alias.clone(),
            local_manifest_digest: app.manifest_digest.clone().expect("app manifest digest"),
            local_config_identity: app.image_id.clone(),
            package_provenance: PackageProvenance {
                schema_version: 1,
                artifact_sha256: "1".repeat(64),
                release_metadata_sha256: "2".repeat(64),
                manifest_sha256: installation.manifest_sha256.clone(),
                package_fingerprint: installation.plan.package_sha256.clone(),
                compose_sha256: installation.compose_sha256.clone(),
            },
            root_source: "embedded_build",
            artifact_name: format!("FactoriX-{version}-linux-amd64-online.zip"),
            artifact_length: 1234,
        };
        let baseline =
            build_installed_baseline_from_source(&registry, id, Channel::Staging, &source)?;
        persist_verified_baseline(&root, &baseline)?;
        Ok(SyntheticInstance {
            _dir: dir,
            registry,
            id,
            root,
            installation,
            manifest,
            source,
            baseline,
        })
    }

    fn candidate_contract(
        baseline: &InstalledBaseline,
        notes: &str,
        min_agent: &str,
        min_schema: u64,
    ) -> Value {
        let _ = (min_agent, min_schema);
        let mut dependencies = serde_json::Map::new();
        for name in ["postgres", "rabbitmq", "tdengine"] {
            let image = baseline.images.get(name).expect("baseline dependency");
            dependencies.insert(
                name.to_owned(),
                json!({
                    "alias": image.alias.clone(),
                    "image_id": image.image_id.clone(),
                    "manifest_digest": image.manifest_digest.clone(),
                }),
            );
        }
        json!({
            "alembic_head": baseline.alembic_head.clone(),
            "dependencies": Value::Object(dependencies),
            "release_notes": notes,
        })
    }

    fn candidate_release_value(
        version: &str,
        baseline: &InstalledBaseline,
        contract: Option<Value>,
        min_agent: &str,
        min_schema: u64,
    ) -> Value {
        let mut value = json!({
            "schema_version": 2,
            "product": "factorix",
            "version": version,
            "source_commit": COMMIT,
            "platform": "linux/amd64",
            "artifact": {
                "name": format!("FactoriX-{version}-linux-amd64-online.zip"),
                "length": 5044,
                "sha256": "a".repeat(64),
            },
            "oci": {
                "reference": format!("factorix/appliance:{version}"),
                "manifest_digest": format!("sha256:{}", "5".repeat(64)),
                "config_identity": format!("sha256:{}", "c".repeat(64)),
            },
            "remote_oci": {
                "repository": REMOTE_REPOSITORY_STAGING,
                "platform": "linux/amd64",
                "manifest_digest": format!("sha256:{}", "d".repeat(64)),
                "config_identity": format!("sha256:{}", "c".repeat(64)),
                "manifest_length": 401,
            },
            "compatibility": {
                "minimum_agent": min_agent,
                "minimum_config_schema": min_schema,
            },
        });
        if let Some(contract) = contract {
            value["app_contract"] = contract;
        }
        value
    }

    fn candidate_provenance(release: &ReleaseMetadata) -> PackageProvenance {
        PackageProvenance {
            schema_version: 1,
            artifact_sha256: release.artifact.sha256.clone(),
            release_metadata_sha256: "b".repeat(64),
            manifest_sha256: "3".repeat(64),
            package_fingerprint: "4".repeat(64),
            compose_sha256: "5".repeat(64),
        }
    }

    fn built_update_target(baseline: &InstalledBaseline) -> Value {
        let current_version = env!("CARGO_PKG_VERSION");
        let contract = candidate_contract(baseline, "App-only release notes", current_version, 1);
        let value = candidate_release_value(
            "1.0.0-beta.2",
            baseline,
            Some(contract),
            current_version,
            1,
        );
        let release = validate_release_metadata_value(
            &value,
            Some("1.0.0-beta.2"),
            Some("linux/amd64"),
            Some(COMMIT),
        )
        .expect("valid candidate release");
        let provenance = candidate_provenance(&release);
        let remote = release.remote_oci.clone().expect("remote oci");
        build_update_target(
            baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &release,
            &provenance,
            &remote,
        )
        .expect("valid target")
    }

    #[test]
    fn app_contract_schema2_validation_is_strict_and_legacy_optional() -> Result<()> {
        let legacy_fixture = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let legacy = candidate_release_value(
            VERSION2,
            &legacy_fixture.baseline,
            None,
            "1.0.0",
            1,
        );
        let parsed = validate_release_metadata_value(
            &legacy,
            Some(VERSION2),
            Some("linux/amd64"),
            Some(COMMIT),
        )?;
        assert!(parsed.app_contract.is_none());

        let fixture = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let contract = candidate_contract(&fixture.baseline, "Notes\n", "1.0.0", 1);
        let mut schema1 = candidate_release_value(VERSION2, &fixture.baseline, Some(contract.clone()), "1.0.0", 1);
        schema1["schema_version"] = json!(1);
        assert!(validate_release_metadata_value(&schema1, None, None, None).is_err());

        let release_value = candidate_release_value(
            VERSION2,
            &fixture.baseline,
            Some(contract),
            "1.0.0",
            1,
        );
        let parsed = validate_release_metadata_value(
            &release_value,
            Some(VERSION2),
            Some("linux/amd64"),
            Some(COMMIT),
        )?;
        let parsed_contract = parsed.app_contract.expect("contract");
        assert_eq!(parsed_contract.alembic_head, "0027_rbac_roles");
        assert_eq!(parsed_contract.release_notes, "Notes\n");
        assert_eq!(parsed_contract.dependencies.len(), 3);

        let valid = candidate_contract(&fixture.baseline, "", "1.0.0", 1);
        let mut cases: Vec<(&str, Value)> = Vec::new();
        let mut missing = valid.clone();
        missing.as_object_mut().unwrap().remove("release_notes");
        cases.push(("missing notes", missing));
        let mut extra = valid.clone();
        extra["extra"] = json!("x");
        cases.push(("extra contract field", extra));
        let mut bad_alembic = valid.clone();
        bad_alembic["alembic_head"] = json!("bad-head");
        cases.push(("bad alembic", bad_alembic));
        let mut too_long = valid.clone();
        too_long["release_notes"] = json!("é".repeat(4001));
        cases.push(("oversized utf8 notes", too_long));
        let mut missing_dep = valid.clone();
        missing_dep["dependencies"].as_object_mut().unwrap().remove("tdengine");
        cases.push(("missing dependency", missing_dep));
        let mut extra_dep = valid.clone();
        extra_dep["dependencies"]["app"] = json!({
            "alias": "factorix/appliance:1.0.0",
            "image_id": format!("sha256:{}", "a".repeat(64)),
            "manifest_digest": format!("sha256:{}", "b".repeat(64)),
        });
        cases.push(("extra dependency", extra_dep));
        let mut bad_alias = valid.clone();
        bad_alias["dependencies"]["postgres"]["alias"] = json!("factorix/postgres@sha256:abc");
        cases.push(("bad dependency alias", bad_alias));
        let mut bad_digest = valid.clone();
        bad_digest["dependencies"]["postgres"]["image_id"] = json!(format!("sha256:{}", "A".repeat(64)));
        cases.push(("bad dependency digest", bad_digest));
        let mut duplicate_alias = valid.clone();
        duplicate_alias["dependencies"]["rabbitmq"]["alias"] =
            valid["dependencies"]["postgres"]["alias"].clone();
        cases.push(("duplicate dependency alias", duplicate_alias));
        for (name, contract) in cases {
            let value = candidate_release_value(
                VERSION2,
                &fixture.baseline,
                Some(contract),
                "1.0.0",
                1,
            );
            let error = validate_release_metadata_value(&value, None, None, None)
                .expect_err("invalid app_contract must be rejected");
            assert!(
                format!("{error:#}").contains("app_contract")
                    || format!("{error:#}").contains("dependency")
                    || format!("{error:#}").contains("release_notes")
                    || format!("{error:#}").contains("alembic"),
                "{name}: {error:#}"
            );
        }
        Ok(())
    }

    #[test]
    fn verified_target_binds_signed_contract_and_rejects_candidate_drift() -> Result<()> {
        let fixture = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let docker = Docker::with_mock("fixture-daemon", Arc::new(NoDocker));
        let baseline = load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Staging,
            &fixture.root.join(UPDATE_BASELINE_FILE),
        )?;
        assert_eq!(baseline, fixture.baseline);
        assert_eq!(baseline.installed_version, VERSION);
        assert_eq!(baseline.source_commit, COMMIT);
        assert_eq!(baseline.alembic_head, "0027_rbac_roles");
        assert_eq!(baseline.channel, "staging");
        assert_eq!(baseline.root_source, "embedded_build");
        assert_eq!(baseline.images.len(), 4);
        assert_eq!(baseline.compose_sha256, fixture.installation.compose_sha256);
        assert_eq!(baseline.env_sha256, fixture.installation.env_sha256);
        assert_eq!(baseline.manifest_sha256, fixture.installation.manifest_sha256);
        assert_eq!(baseline.package_fingerprint, fixture.installation.plan.package_sha256);
        assert_eq!(baseline.artifact_sha256, fixture.source.package_provenance.artifact_sha256);
        assert_eq!(
            baseline.release_metadata_sha256,
            fixture.source.package_provenance.release_metadata_sha256
        );

        let target = built_update_target(&baseline);
        verify_staged_update_target(&target).expect("valid target");
        assert_eq!(target["schema_version"], 1);
        assert_eq!(target["release_id"].as_str(), Some("b".repeat(64).as_str()));
        assert_eq!(
            target["release_metadata_sha256"].as_str(),
            Some("b".repeat(64).as_str())
        );
        assert_eq!(target["channel"], "staging");
        assert_eq!(target["remote_repository"], REMOTE_REPOSITORY_STAGING);
        assert_eq!(target["release_version"], VERSION2);
        assert_eq!(target["source_commit"], COMMIT);
        assert_eq!(target["alembic_head"], "0027_rbac_roles");
        assert_eq!(target["version_relation"], "newer");
        assert_eq!(target["update_available"], true);
        assert_eq!(target["root_source"], "embedded_build");
        assert_eq!(target["release_notes"], "App-only release notes");
        assert_eq!(
            target["package"]["release_metadata_sha256"].as_str(),
            Some("b".repeat(64).as_str())
        );
        assert_eq!(
            target["package"]["artifact_sha256"].as_str(),
            Some("a".repeat(64).as_str())
        );
        assert_eq!(
            target["app_image"]["alias"].as_str(),
            Some(format!("factorix/appliance:{VERSION2}").as_str())
        );
        assert_eq!(target["app_image"]["reference"], target["app_image"]["alias"]);
        assert_eq!(
            target["app_image"]["engine_id"].as_str(),
            Some(format!("sha256:{}", "c".repeat(64)).as_str())
        );
        assert_eq!(
            target["app_image"]["manifest_digest"].as_str(),
            Some(format!("sha256:{}", "d".repeat(64)).as_str())
        );
        assert_eq!(target["app_image"]["repository"], REMOTE_REPOSITORY_STAGING);
        assert_eq!(target["app_image"]["platform"], "linux/amd64");
        for name in ["postgres", "rabbitmq", "tdengine"] {
            let image = baseline.images.get(name).expect("baseline image");
            assert_eq!(
                target["dependencies"][name]["alias"].as_str(),
                Some(image.alias.as_str())
            );
            assert_eq!(
                target["dependencies"][name]["image_id"].as_str(),
                Some(image.image_id.as_str())
            );
            assert_eq!(
                target["dependencies"][name]["manifest_digest"].as_str(),
                Some(image.manifest_digest.as_str())
            );
        }
        let plan_id = target["plan_id"].as_str().unwrap().to_owned();
        assert!(is_lowercase_hex(&plan_id, 64));
        assert_eq!(
            built_update_target(&baseline)["plan_id"].as_str(),
            Some(plan_id.as_str())
        );

        let current_version = env!("CARGO_PKG_VERSION");
        let contract = candidate_contract(&baseline, "App-only release notes", current_version, 1);
        let release_value = candidate_release_value(
            VERSION2,
            &baseline,
            Some(contract),
            current_version,
            1,
        );
        let release = validate_release_metadata_value(
            &release_value,
            Some(VERSION2),
            Some("linux/amd64"),
            Some(COMMIT),
        )?;
        let provenance = candidate_provenance(&release);
        let remote = release.remote_oci.clone().unwrap();

        let other_repo = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/other",
            &release,
            &provenance,
            &remote,
        )?;
        assert_ne!(other_repo["plan_id"].as_str(), Some(plan_id.as_str()));

        let mut different_notes = release.clone();
        different_notes.app_contract.as_mut().unwrap().release_notes = "Different notes".into();
        let notes_target = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &different_notes,
            &provenance,
            &remote,
        )?;
        assert_eq!(
            notes_target["release_id"].as_str(),
            target["release_metadata_sha256"].as_str()
        );
        assert_ne!(notes_target["plan_id"].as_str(), Some(plan_id.as_str()));

        let mut migration = release.clone();
        migration.app_contract.as_mut().unwrap().alembic_head = "0028_new_migration".into();
        let error = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &migration,
            &provenance,
            &remote,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("database migration"), "{error:#}");

        let mut changed_dep = release.clone();
        changed_dep
            .app_contract
            .as_mut()
            .unwrap()
            .dependencies
            .get_mut("postgres")
            .unwrap()
            .image_id = format!("sha256:{}", "f".repeat(64));
        let error = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &changed_dep,
            &provenance,
            &remote,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("changes dependency image"), "{error:#}");

        let mut no_contract = release.clone();
        no_contract.app_contract = None;
        let error = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &no_contract,
            &provenance,
            &remote,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("lacks required app_contract"), "{error:#}");

        let mut future_agent = release.clone();
        future_agent.compatibility.minimum_agent = "999.0.0".into();
        let error = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &future_agent,
            &provenance,
            &remote,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("newer agent version"), "{error:#}");

        let mut future_schema = release.clone();
        future_schema.compatibility.minimum_config_schema = 2;
        let error = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &future_schema,
            &provenance,
            &remote,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("configuration schema"), "{error:#}");

        let mut bad_alias = release;
        bad_alias.oci.reference = "factorix/appliance@sha256:abc".into();
        let error = build_update_target(
            &baseline,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &bad_alias,
            &provenance,
            &remote,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("invalid image tag") || format!("{error:#}").contains("invalid"), "{error:#}");
        Ok(())
    }

    #[test]
    fn verify_staged_update_target_rejects_tampering_and_unknown_fields() {
        let fixture = synthetic_instance(VERSION, "0027_rbac_roles").unwrap();
        let baseline = fixture.baseline.clone();
        let target = built_update_target(&baseline);
        verify_staged_update_target(&target).expect("valid target");

        let mut manifest_engine = target.clone();
        manifest_engine["app_image"]["engine_id"] = target["app_image"]["manifest_digest"].clone();
        verify_staged_update_target(&manifest_engine).expect("manifest digest is an observed engine id");

        let mutations: Vec<(&str, fn(&mut Value))> = vec![
            ("schema_version", |v| v["schema_version"] = json!(2)),
            ("plan_id short", |v| v["plan_id"] = json!("abc")),
            ("plan_id upper", |v| v["plan_id"] = json!("A".repeat(64))),
            ("release_id mismatch", |v| v["release_id"] = json!("f".repeat(64))),
            ("channel stable", |v| v["channel"] = json!("stable")),
            ("channel repository mismatch", |v| {
                v["channel"] = json!("internal")
            }),
            ("remote_repository", |v| v["remote_repository"] = json!(REMOTE_REPOSITORY_INTERNAL)),
            ("release_version", |v| v["release_version"] = json!("not-a-version")),
            ("source_commit", |v| v["source_commit"] = json!("A".repeat(40))),
            ("alembic_head", |v| v["alembic_head"] = json!("bad-head")),
            ("version_relation", |v| v["version_relation"] = json!("same")),
            ("update_available", |v| v["update_available"] = json!(false)),
            ("release_notes type", |v| v["release_notes"] = json!(5)),
            ("release_notes size", |v| v["release_notes"] = json!("é".repeat(4001))),
            ("compatibility schema", |v| v["compatibility"]["minimum_config_schema"] = json!(2)),
            ("compatibility agent", |v| v["compatibility"]["minimum_agent"] = json!("999.0.0")),
            ("package digest", |v| v["package"]["manifest_sha256"] = json!("ABC")),
            ("package metadata mismatch", |v| {
                v["package"]["release_metadata_sha256"] = json!("f".repeat(64))
            }),
            ("package extra", |v| v["package"]["extra"] = json!(1)),
            ("app alias @", |v| v["app_image"]["alias"] = json!("factorix/appliance@sha256:abc")),
            ("app reference differs", |v| v["app_image"]["reference"] = json!("factorix/appliance:other")),
            ("app engine mismatch", |v| {
                v["app_image"]["engine_id"] = json!(format!("sha256:{}", "f".repeat(64)))
            }),
            ("app config digest", |v| v["app_image"]["config_identity"] = json!("abc")),
            ("app repository", |v| {
                v["app_image"]["repository"] = json!(REMOTE_REPOSITORY_INTERNAL)
            }),
            ("app platform", |v| v["app_image"]["platform"] = json!("windows/amd64")),
            ("dependencies missing", |v| {
                v["dependencies"].as_object_mut().unwrap().remove("tdengine");
            }),
            ("dependencies extra", |v| {
                v["dependencies"]["app"] = v["dependencies"]["postgres"].clone();
            }),
            ("dependency alias", |v| {
                v["dependencies"]["postgres"]["alias"] = json!("factorix/postgres@repo")
            }),
            ("dependency digest", |v| {
                v["dependencies"]["postgres"]["image_id"] = json!("sha256:abc")
            }),
            ("root_source", |v| v["root_source"] = json!("caller_file")),
            ("unknown top field", |v| v["extra"] = json!(true)),
        ];
        for (name, mutate) in mutations {
            let mut candidate = target.clone();
            mutate(&mut candidate);
            assert!(
                verify_staged_update_target(&candidate).is_err(),
                "{name} must be rejected"
            );
        }
        let mut missing_plan = target.clone();
        missing_plan.as_object_mut().unwrap().remove("plan_id");
        assert!(verify_staged_update_target(&missing_plan).is_err());
    }

    #[test]
    fn saved_baseline_detects_on_disk_and_configuration_drift() -> Result<()> {
        let fixture = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let docker = Docker::with_mock("fixture-daemon", Arc::new(NoDocker));
        let baseline_path = fixture.root.join(UPDATE_BASELINE_FILE);
        let baseline = load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Staging,
            &baseline_path,
        )?;

        let error = load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Internal,
            &baseline_path,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("channel mismatch"), "{error:#}");

        let wrong_daemon = Docker::with_mock("other-daemon", Arc::new(NoDocker));
        let error = load_verified_baseline(
            &fixture.registry,
            &wrong_daemon,
            fixture.id,
            Channel::Staging,
            &baseline_path,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("another Docker daemon"), "{error:#}");

        let original_manifest = fs::read(fixture.root.join("release-manifest.json"))?;
        let mut tampered = original_manifest.clone();
        tampered.push(b'\n');
        fs::write(fixture.root.join("release-manifest.json"), &tampered)?;
        assert!(load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Staging,
            &baseline_path,
        )
        .is_err());
        fs::write(fixture.root.join("release-manifest.json"), &original_manifest)?;

        let mut changed = baseline.clone();
        changed.installed_version = "9.9.9".into();
        registry::write_json(&baseline_path, &changed)?;
        let error = load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Staging,
            &baseline_path,
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("version mismatch"), "{error:#}");
        registry::write_json(&baseline_path, &baseline)?;

        let mut changed = baseline.clone();
        changed.daemon_id = "other-daemon".into();
        registry::write_json(&baseline_path, &changed)?;
        assert!(load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Staging,
            &baseline_path,
        )
        .is_err());
        registry::write_json(&baseline_path, &baseline)?;

        let mut changed = baseline.clone();
        changed.root_source = "caller_file".into();
        registry::write_json(&baseline_path, &changed)?;
        assert!(load_verified_baseline(
            &fixture.registry,
            &docker,
            fixture.id,
            Channel::Staging,
            &baseline_path,
        )
        .is_err());
        registry::write_json(&baseline_path, &baseline)?;

        let mut wrong_source = fixture.source.clone();
        wrong_source.root_source = "caller_file";
        assert!(build_installed_baseline_from_source(
            &fixture.registry,
            fixture.id,
            Channel::Staging,
            &wrong_source,
        )
        .is_err());
        let mut wrong_version = fixture.source.clone();
        wrong_version.version = VERSION2.into();
        assert!(build_installed_baseline_from_source(
            &fixture.registry,
            fixture.id,
            Channel::Staging,
            &wrong_version,
        )
        .is_err());
        Ok(())
    }

    #[tokio::test]
    async fn enrollment_requires_exact_signed_history_and_never_downgrades() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let mut opts = options(
            Channel::Staging,
            fixtures_root().join("signed_oci_v2"),
            trusted_root("signed-oci-v2"),
            tmp.path().join("state"),
        );
        let no_docker = || -> Result<Docker> { bail!("Enrollment must not pull an image") };
        opts.installed_version = Some(VERSION.to_owned());
        let check = verify_channel(opts.clone(), no_docker, true).await?;
        assert_eq!(check.installed.as_ref().unwrap().version, VERSION);
        assert_eq!(check.installed, check.active);

        // An older installer must not inherit the active release's provenance.
        opts.installed_version = Some("0.9.0".to_owned());
        let err = verify_channel(opts.clone(), no_docker, true).await.err().unwrap();
        assert!(err.to_string().contains("signed history"));
        opts.installed_version = Some(VERSION2.to_owned());
        let err = verify_channel(opts, no_docker, true).await.err().unwrap();
        assert!(err.to_string().contains("older than the installation"));
        Ok(())
    }

    #[test]
    fn signed_fixture_check_enrolls_same_version_and_rejects_missing_app_contract() -> Result<()> {
        let docker = Docker::with_mock("fixture-daemon", Arc::new(NoDocker));
        let repository = fixtures_root().join("signed_oci_v2");
        let trusted = trusted_root("signed-oci-v2");

        let current = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let baseline_before = fs::read(current.root.join(UPDATE_BASELINE_FILE))?;
        let output = check_verified_update_with_root(
            &docker,
            &current.registry,
            current.id,
            Channel::Staging,
            repository.to_str().unwrap(),
            RootSource::CallerFile(trusted.clone()),
        )?;
        assert_eq!(output["schema_version"], 1);
        assert_eq!(output["up_to_date"], true);
        assert_eq!(output["update_available"], false);
        assert_eq!(output["version_relation"], "same");
        assert!(output["plan_id"].is_null());
        assert!(output["release_id"].is_null());
        assert_eq!(fs::read(current.root.join(UPDATE_BASELINE_FILE))?, baseline_before);

        let older = synthetic_instance("0.9.0", "0027_rbac_roles")?;
        let error = check_verified_update_with_root(
            &docker,
            &older.registry,
            older.id,
            Channel::Staging,
            repository.to_str().unwrap(),
            RootSource::CallerFile(trusted.clone()),
        )
        .unwrap_err();
        assert!(
            format!("{error:#}").contains("lacks required app_contract"),
            "{error:#}"
        );

        let error = stage_verified_update_app_with_root(
            &docker,
            &current.registry,
            current.id,
            Channel::Staging,
            repository.to_str().unwrap(),
            &"a".repeat(64),
            &"b".repeat(64),
            RootSource::CallerFile(trusted),
        )
        .unwrap_err();
        assert!(
            format!("{error:#}").contains("No newer signed release is available to stage"),
            "{error:#}"
        );
        Ok(())
    }

    #[test]
    fn stage_validates_expected_identifiers_before_touching_instance_or_docker() {
        let dir = tempfile::tempdir().unwrap();
        let registry = Registry {
            root: dir.path().join("uninitialized"),
        };
        let docker = Docker::with_mock("fixture-daemon", Arc::new(NoDocker));
        let id = Uuid::parse_str("11111111-1111-4111-8111-111111111111").unwrap();
        let error = stage_verified_update_app(
            &docker,
            &registry,
            id,
            Channel::Staging,
            "https://updates.example.test/factorix",
            "not-a-plan",
            &"a".repeat(64),
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("Invalid expected update plan_id"), "{error:#}");
        let error = stage_verified_update_app(
            &docker,
            &registry,
            id,
            Channel::Staging,
            "https://updates.example.test/factorix",
            &"a".repeat(64),
            "not-a-release",
        )
        .unwrap_err();
        assert!(format!("{error:#}").contains("Invalid expected update release_id"), "{error:#}");
    }


    #[test]
    fn remove_update_state_removes_only_owned_files_and_directories() -> Result<()> {
        let fixture = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let state_staging = fixture.root.join("update-state-staging");
        let state_internal = fixture.root.join("update-state-internal");
        crate::host::secure_dir(&state_staging)?;
        crate::host::secure_dir(&state_internal)?;
        registry::write(&state_staging.join("timestamp.json"), b"{}")?;
        registry::write(&state_staging.join(".update.lock"), b"")?;
        let work = state_staging.join(".work-11111111-1111-4111-8111-111111111111");
        crate::host::secure_dir(&work)?;
        registry::write(&work.join("root.json"), b"{}")?;
        registry::write(&state_internal.join("timestamp.json"), b"{}")?;
        registry::write(&fixture.root.join("unrelated.txt"), b"keep")?;

        remove_update_state(&fixture.root)?;
        assert!(!fixture.root.join(UPDATE_BASELINE_FILE).exists());
        assert!(!state_staging.exists());
        assert!(!state_internal.exists());
        assert_eq!(fs::read(fixture.root.join("unrelated.txt"))?, b"keep");
        assert!(fixture.root.join("installation.json").is_file());
        remove_update_state(&fixture.root)?;
        Ok(())
    }


    #[test]
    fn promotion_requires_enrolled_baseline_valid_target_and_committed_b_files() -> Result<()> {
        let fixture = synthetic_instance(VERSION, "0027_rbac_roles")?;
        let docker = Docker::with_mock("fixture-daemon", Arc::new(NoDocker));
        assert_eq!(
            verified_update_baseline_path(&fixture.registry, fixture.id),
            fixture.root.join(UPDATE_BASELINE_FILE)
        );
        let mut target = built_update_target(&fixture.baseline);
        target["package"]["package_fingerprint"] =
            json!(fixture.installation.plan.package_sha256);
        target["package"]["compose_sha256"] = json!(fixture.installation.compose_sha256);
        let error = promote_verified_update_baseline(&docker, &fixture.registry, fixture.id, &json!({}))
            .unwrap_err();
        assert!(format!("{error:#}").contains("staged update target"), "{error:#}");
        let error = promote_verified_update_baseline(
            &docker,
            &fixture.registry,
            fixture.id,
            &target,
        )
        .unwrap_err();
        assert!(
            format!("{error:#}").contains("Managed installation version does not match"),
            "{error:#}"
        );
        fs::remove_file(fixture.root.join(UPDATE_BASELINE_FILE))?;
        let error = promote_verified_update_baseline(
            &docker,
            &fixture.registry,
            fixture.id,
            &target,
        )
        .unwrap_err();
        assert!(
            format!("{error:#}").contains("baseline is not enrolled"),
            "{error:#}"
        );
        Ok(())
    }

}
