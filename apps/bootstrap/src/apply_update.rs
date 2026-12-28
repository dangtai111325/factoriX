//! App-only OTA replacement transaction with durable journal and startup reconciliation.
//!
//! The transaction accepts only the normalized target produced by an authenticated
//! `release_channel` check/stage flow. It replaces only the `app` service, preserves
//! every data-service container and volume, never migrates the schema, and rolls back
//! only before the durable `COMMIT_INTENT` point.

use crate::{
    docker::{Docker, SiteOverlay},
    journal::Journal,
    lifecycle,
    registry::{self, Installation, Registry},
    update_transaction::{
        decide, Action, CandidateHealth, Decision, Observation, Phase, Placement, Writers,
    },
    verification::{self, Manifest},
};
use anyhow::{anyhow, bail, ensure, Context, Result};
use base64::{engine::general_purpose::STANDARD as BASE64, Engine as _};
use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;
use std::time::Duration;
use uuid::Uuid;

const APP_COMPOSE_ARGS: &[&str] = &[
    "up",
    "-d",
    "--no-deps",
    "--no-build",
    "--pull",
    "never",
    "--wait",
    "--wait-timeout",
    "120",
    "app",
];
const DATA_SERVICES: [&str; 3] = ["postgres", "rabbitmq", "tdengine"];
const JOURNAL_SCHEMA_VERSION: u32 = 1;
const REPOSITORY_STAGING: &str = "ghcr.io/dangtai111325/factorix-appliance-staging";
const REPOSITORY_INTERNAL: &str = "ghcr.io/dangtai111325/factorix-appliance";

#[derive(Clone, Debug, Deserialize, Serialize)]
struct Compatibility {
    minimum_agent: String,
    minimum_config_schema: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct PackageFacts {
    artifact_sha256: String,
    release_metadata_sha256: String,
    manifest_sha256: String,
    package_fingerprint: String,
    compose_sha256: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct AppImageFacts {
    alias: String,
    #[serde(default)]
    reference: String,
    engine_id: String,
    config_identity: String,
    manifest_digest: String,
    repository: String,
    platform: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct DependencyImage {
    alias: String,
    image_id: String,
    #[serde(default)]
    manifest_digest: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct Dependencies {
    postgres: DependencyImage,
    rabbitmq: DependencyImage,
    tdengine: DependencyImage,
}

impl Dependencies {
    fn entries(&self) -> [(&'static str, &DependencyImage); 3] {
        [
            ("postgres", &self.postgres),
            ("rabbitmq", &self.rabbitmq),
            ("tdengine", &self.tdengine),
        ]
    }

    fn require_matches(&self, manifest: &Manifest) -> Result<()> {
        for (service, dependency) in self.entries() {
            let expected = manifest
                .images
                .get(service)
                .ok_or_else(|| anyhow!("Installed manifest has no {service} image"))?;
            ensure!(
                dependency.alias == expected.alias
                    && dependency.image_id == expected.image_id
                    && dependency.manifest_digest == expected.manifest_digest,
                "Staged update dependency {service} differs from the installed manifest"
            );
        }
        Ok(())
    }
}

/// Normalized, internally verified target emitted by release_channel.
#[derive(Clone, Debug, Deserialize, Serialize)]
struct TargetFacts {
    schema_version: u32,
    plan_id: String,
    release_id: String,
    channel: String,
    remote_repository: String,
    release_version: String,
    source_commit: String,
    alembic_head: String,
    version_relation: String,
    release_metadata_sha256: String,
    compatibility: Compatibility,
    package: PackageFacts,
    app_image: AppImageFacts,
    dependencies: Dependencies,
    root_source: String,
    #[serde(default)]
    release_notes: Value,
    #[serde(default)]
    update_available: Option<bool>,
    #[serde(default)]
    up_to_date: Option<bool>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct UpdateJournal {
    schema_version: u32,
    operation_id: Uuid,
    instance_id: Uuid,
    daemon_id: String,
    project: String,
    provisioning_id: Uuid,
    plan_id: String,
    release_id: String,
    target_sha256: String,
    previous_version: String,
    candidate_version: String,
    source_commit: String,
    alembic_head: String,
    previous_plan_package_sha256: String,
    previous_plan_hash: String,
    candidate_plan_package_sha256: String,
    candidate_plan_hash: String,
    previous_app_alias: String,
    previous_app_image_id: String,
    previous_app_manifest_digest: Option<String>,
    previous_app_engine_id: String,
    previous_app_container_id: String,
    candidate_app_alias: String,
    candidate_app_image_id: String,
    candidate_app_manifest_digest: String,
    candidate_app_engine_id: String,
    candidate_app_container_id: Option<String>,
    previous_app_was_running: bool,
    previous_data_containers: BTreeMap<String, String>,
    previous_manifest_b64: String,
    candidate_manifest_b64: String,
    previous_manifest_sha256: String,
    candidate_manifest_sha256: String,
    previous_env_sha256: String,
    candidate_env_sha256: String,
    previous_compose_sha256: String,
    previous_installation_state: String,
    previous_history_existed: bool,
    previous_history: Vec<String>,
    candidate_history: Vec<String>,
    target_json: Value,
    phase: Phase,
    sequence: u64,
    created_at: String,
    updated_at: String,
}

impl UpdateJournal {
    fn previous_manifest(&self) -> Result<Manifest> {
        let bytes = decode_b64(&self.previous_manifest_b64)?;
        ensure!(
            sha256_hex(&bytes) == self.previous_manifest_sha256,
            "Previous release manifest snapshot hash differs"
        );
        let manifest: Manifest = serde_json::from_slice(&bytes)
            .context("Previous release manifest snapshot is malformed")?;
        manifest.validate()?;
        Ok(manifest)
    }

    fn candidate_manifest(&self) -> Result<Manifest> {
        let bytes = decode_b64(&self.candidate_manifest_b64)?;
        ensure!(
            sha256_hex(&bytes) == self.candidate_manifest_sha256,
            "Candidate release manifest snapshot hash differs"
        );
        let manifest: Manifest = serde_json::from_slice(&bytes)
            .context("Candidate release manifest snapshot is malformed")?;
        manifest.validate()?;
        Ok(manifest)
    }
}

#[derive(Clone, Debug)]
struct ContainerSnapshot {
    id: String,
    image_id: String,
    config_image: String,
    release_version: String,
    running: bool,
    status: String,
    health: String,
    info: Value,
}

impl ContainerSnapshot {
    fn healthy(&self) -> bool {
        self.running && (self.health.is_empty() || self.health == "healthy")
    }
}

#[derive(Clone, Debug)]
struct ObservedPlacement {
    placement: Placement,
    app: Option<ContainerSnapshot>,
    containers: BTreeMap<String, ContainerSnapshot>,
}

struct Prepared {
    target: TargetFacts,
    previous_manifest: Manifest,
    previous_manifest_bytes: Vec<u8>,
    candidate_manifest: Manifest,
    candidate_manifest_bytes: Vec<u8>,
    candidate_env_sha256: String,
    previous_app_engine_id: String,
    previous_app_container_id: String,
    previous_data_containers: BTreeMap<String, String>,
    previous_history_existed: bool,
    previous_history: Vec<String>,
    candidate_history: Vec<String>,
}

type VerifyRelease<'a> =
    &'a dyn Fn(&Docker, &Path, &Installation, &Journal, &Manifest) -> Result<Value>;
type PromoteBaseline<'a> = &'a dyn Fn(&Docker, &Registry, Uuid, &Value) -> Result<()>;

fn sha256_hex(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

fn is_hex64(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn is_sha256_id(value: &str) -> bool {
    value.strip_prefix("sha256:").is_some_and(is_hex64)
}

fn is_full_container_id(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

fn is_lower_hex_commit(value: &str) -> bool {
    (7..=64).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn is_valid_alembic_head(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 120
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
}

fn encode_b64(bytes: &[u8]) -> String {
    BASE64.encode(bytes)
}

fn decode_b64(value: &str) -> Result<Vec<u8>> {
    BASE64.decode(value).context("Invalid base64 snapshot")
}

fn validate_journal_shape(journal: &UpdateJournal, id: Uuid, daemon_id: &str) -> Result<()> {
    ensure!(journal.schema_version == JOURNAL_SCHEMA_VERSION, "Unsupported update journal schema");
    ensure!(
        journal.instance_id == id && journal.daemon_id == daemon_id && !journal.operation_id.is_nil()
    );
    ensure!(!journal.project.is_empty() && journal.provisioning_id != Uuid::nil());
    ensure!(
        is_hex64(&journal.plan_id)
            && is_hex64(&journal.release_id)
            && is_hex64(&journal.target_sha256),
        "Update journal binding digest is invalid"
    );
    ensure!(
        verification::valid_release_version_label(&journal.previous_version)
            && verification::valid_release_version_label(&journal.candidate_version)
            && journal.previous_version != journal.candidate_version
    );
    ensure!(is_lower_hex_commit(&journal.source_commit));
    ensure!(is_valid_alembic_head(&journal.alembic_head));
    ensure!(
        is_hex64(&journal.previous_plan_package_sha256)
            && is_hex64(&journal.previous_plan_hash)
            && is_hex64(&journal.candidate_plan_package_sha256)
            && is_hex64(&journal.candidate_plan_hash),
        "Update journal plan binding digest is invalid"
    );
    ensure!(
        is_sha256_id(&journal.previous_app_image_id)
            && is_sha256_id(&journal.candidate_app_image_id)
            && is_sha256_id(&journal.candidate_app_manifest_digest)
            && is_sha256_id(&journal.candidate_app_engine_id)
            && is_sha256_id(&journal.previous_app_engine_id)
    );
    if let Some(digest) = &journal.previous_app_manifest_digest {
        ensure!(is_sha256_id(digest));
    }
    ensure!(
        is_full_container_id(&journal.previous_app_container_id)
            && journal.previous_app_was_running,
        "Update journal baseline container identity is invalid"
    );
    if let Some(candidate) = &journal.candidate_app_container_id {
        ensure!(is_full_container_id(candidate));
    }
    ensure!(
        journal.previous_data_containers.len() == DATA_SERVICES.len()
            && DATA_SERVICES.iter().all(|service| journal
                .previous_data_containers
                .get(*service)
                .is_some_and(|id| is_full_container_id(id))),
        "Update journal data-service inventory is invalid"
    );
    ensure!(
        is_hex64(&journal.previous_manifest_sha256)
            && is_hex64(&journal.candidate_manifest_sha256)
            && is_hex64(&journal.previous_env_sha256)
            && is_hex64(&journal.candidate_env_sha256)
            && is_hex64(&journal.previous_compose_sha256),
        "Update journal file digest is invalid"
    );
    ensure!(journal.sequence >= 1);
    ensure!(
        matches!(
            journal.previous_installation_state.as_str(),
            "READY" | "AWAITING_FIRST_RUN"
        ),
        "Update journal baseline installation state is invalid"
    );
    ensure!(journal.previous_history.len() <= 128 && journal.candidate_history.len() <= 128);
    ensure!(journal
        .candidate_history
        .contains(&journal.candidate_version));
    ensure!(journal
        .previous_history
        .contains(&journal.previous_version));
    let previous_manifest = journal.previous_manifest()?;
    let candidate_manifest = journal.candidate_manifest()?;
    ensure!(previous_manifest.version == journal.previous_version);
    ensure!(candidate_manifest.version == journal.candidate_version);
    ensure!(candidate_manifest.source_commit == journal.source_commit);
    ensure!(candidate_manifest.alembic_head == journal.alembic_head);
    ensure!(previous_manifest.alembic_head == journal.alembic_head);
    ensure!(previous_manifest.schema_version == 2 && previous_manifest.is_online());
    ensure!(candidate_manifest.schema_version == 2 && candidate_manifest.is_online());
    verify_staged_target(&journal.target_json)?;
    let target: TargetFacts = serde_json::from_value(journal.target_json.clone())
        .context("Update journal target snapshot is malformed")?;
    ensure!(
        target.plan_id == journal.plan_id
            && target.release_id == journal.release_id
            && target.release_version == journal.candidate_version
            && target.source_commit == journal.source_commit
            && target.alembic_head == journal.alembic_head
            && target.app_image.alias == journal.candidate_app_alias
            && target.app_image.config_identity == journal.candidate_app_image_id
            && target.app_image.manifest_digest == journal.candidate_app_manifest_digest
            && target.app_image.engine_id == journal.candidate_app_engine_id,
        "Update journal target snapshot differs from its binding"
    );
    ensure!(
        sha256_hex(&serde_json::to_vec(&journal.target_json)?) == journal.target_sha256,
        "Update journal target snapshot hash differs"
    );
    Ok(())
}

fn verify_staged_target(target: &Value) -> Result<()> {
    crate::release_channel::verify_staged_update_target(target)
}

fn expected_repository(channel: &str) -> Result<&'static str> {
    match channel {
        "staging" => Ok(REPOSITORY_STAGING),
        "internal" => Ok(REPOSITORY_INTERNAL),
        other => bail!("Unsupported staged update channel {other}"),
    }
}

fn validate_target(
    target: &TargetFacts,
    installation: &Installation,
    previous_manifest: &Manifest,
) -> Result<()> {
    ensure!(target.schema_version == 1, "Unsupported staged update target schema");
    ensure!(
        matches!(target.channel.as_str(), "staging" | "internal"),
        "Staged update channel is not allowed"
    );
    if let Some(false) = target.update_available {
        bail!("Staged update target is not available");
    }
    if let Some(true) = target.up_to_date {
        bail!("Staged update target reports the installation is already up to date");
    }
    ensure!(
        target.version_relation == "newer",
        "Staged update target is not a forward update"
    );
    ensure!(
        target.root_source == "embedded_build",
        "Staged update target was not verified by the embedded trust root"
    );
    ensure!(
        is_hex64(&target.plan_id)
            && is_hex64(&target.release_id)
            && is_hex64(&target.release_metadata_sha256),
        "Staged update binding digest is invalid"
    );
    ensure!(
        target.release_id == target.release_metadata_sha256
            && target.package.release_metadata_sha256 == target.release_metadata_sha256,
        "Staged update release metadata binding differs"
    );
    for digest in [
        &target.package.artifact_sha256,
        &target.package.manifest_sha256,
        &target.package.package_fingerprint,
        &target.package.compose_sha256,
    ] {
        ensure!(is_hex64(digest), "Staged update package digest is invalid");
    }
    ensure!(
        target.package.compose_sha256 == installation.compose_sha256,
        "Staged package Compose contract differs from the installed deployment"
    );
    ensure!(
        is_lower_hex_commit(&target.source_commit),
        "Staged release source commit is invalid"
    );
    ensure!(
        verification::valid_release_version_label(&target.release_version),
        "Staged release version is invalid"
    );
    let installed_version = semver::Version::parse(&installation.release_version)
        .context("Installed release version is not SemVer")?;
    let candidate_version = semver::Version::parse(&target.release_version)
        .context("Staged release version is not SemVer")?;
    ensure!(
        candidate_version > installed_version,
        "Staged release version is not newer than the installed release"
    );
    let minimum_agent = semver::Version::parse(&target.compatibility.minimum_agent)
        .context("Staged compatibility minimum_agent is not SemVer")?;
    let agent_version = semver::Version::parse(env!("CARGO_PKG_VERSION"))
        .context("Manager agent version is not SemVer")?;
    ensure!(
        minimum_agent <= agent_version,
        "Staged release requires a newer manager agent"
    );
    ensure!(
        target.compatibility.minimum_config_schema <= 1,
        "Staged release requires an unsupported configuration schema"
    );
    let repository = expected_repository(&target.channel)?;
    ensure!(
        target.remote_repository.as_str() == repository
            && target.app_image.repository.as_str() == repository,
        "Staged release repository does not match its channel"
    );
    ensure!(
        target.app_image.platform == "linux/amd64",
        "Staged application image platform is not linux/amd64"
    );
    let reference = if target.app_image.reference.is_empty() {
        &target.app_image.alias
    } else {
        &target.app_image.reference
    };
    ensure!(
        target.app_image.alias.as_str() == reference.as_str(),
        "Staged application image alias and reference differ"
    );
    ensure!(
        is_sha256_id(&target.app_image.engine_id)
            && is_sha256_id(&target.app_image.config_identity)
            && is_sha256_id(&target.app_image.manifest_digest)
            && (target.app_image.engine_id == target.app_image.config_identity
                || target.app_image.engine_id == target.app_image.manifest_digest),
        "Staged application image identity is invalid"
    );
    ensure!(
        is_valid_alembic_head(&target.alembic_head),
        "Staged release Alembic head is invalid"
    );
    ensure!(
        target.alembic_head == previous_manifest.alembic_head,
        "Staged release requires a database schema migration; app-only update refused"
    );
    target.dependencies.require_matches(previous_manifest)?;
    Ok(())
}

fn rewrite_env_bytes(bytes: &[u8], app_alias: &str, release_version: &str) -> Result<Vec<u8>> {
    ensure!(
        !app_alias.is_empty()
            && app_alias.bytes().all(|byte| byte.is_ascii_graphic() && byte != b'$'),
        "Invalid application image alias for installation environment"
    );
    ensure!(
        verification::valid_release_version_label(release_version),
        "Invalid release version for installation environment"
    );
    let text = std::str::from_utf8(bytes).context("Installation environment is not UTF-8")?;
    ensure!(
        !text.contains('\r') && !text.contains('\0'),
        "Installation environment contains a control character"
    );
    let mut output = String::with_capacity(text.len() + app_alias.len() + release_version.len());
    let mut seen_image = false;
    let mut seen_version = false;
    for line in text.split_inclusive('\n') {
        let (body, newline) = match line.strip_suffix('\n') {
            Some(body) => (body, "\n"),
            None => (line, ""),
        };
        if let Some((key, _)) = body.split_once('=') {
            if key == "FX_APP_IMAGE" {
                ensure!(!seen_image, "Installation environment repeats FX_APP_IMAGE");
                output.push_str("FX_APP_IMAGE=");
                output.push_str(app_alias);
                output.push_str(newline);
                seen_image = true;
                continue;
            }
            if key == "FX_RELEASE_VERSION" {
                ensure!(!seen_version, "Installation environment repeats FX_RELEASE_VERSION");
                output.push_str("FX_RELEASE_VERSION=");
                output.push_str(release_version);
                output.push_str(newline);
                seen_version = true;
                continue;
            }
        }
        output.push_str(line);
    }
    ensure!(
        seen_image && seen_version,
        "Installation environment is missing release version or app image keys"
    );
    Ok(output.into_bytes())
}

fn rewrite_env_from_disk(root: &Path, app_alias: &str, release_version: &str) -> Result<Vec<u8>> {
    let path = root.join(verification::ENV_FILE);
    registry::no_links(&path)?;
    let metadata = fs::symlink_metadata(&path)
        .with_context(|| format!("Missing {}", verification::ENV_FILE))?;
    ensure!(
        metadata.file_type().is_file() && metadata.len() <= 128 * 1024,
        "Installation environment is not a bounded regular file"
    );
    let bytes = fs::read(&path)?;
    rewrite_env_bytes(&bytes, app_alias, release_version)
}

fn write_manifest_bytes(root: &Path, bytes: &[u8], expected_sha256: &str) -> Result<()> {
    ensure!(
        sha256_hex(bytes) == expected_sha256,
        "Release manifest snapshot does not match its recorded hash"
    );
    registry::write(&root.join("release-manifest.json"), bytes)
}

fn write_history(root: &Path, history: &[String]) -> Result<()> {
    registry::write_json(
        &root.join(verification::RELEASE_VERSIONS_FILE),
        &history.to_vec(),
    )
}

fn remove_history(root: &Path) -> Result<()> {
    let path = root.join(verification::RELEASE_VERSIONS_FILE);
    if fs::symlink_metadata(&path).is_ok() {
        registry::no_links(&path)?;
        let metadata = fs::symlink_metadata(&path)?;
        ensure!(metadata.file_type().is_file(), "Release history path is not a regular file");
        fs::remove_file(&path)?;
    }
    Ok(())
}

fn installation_for_previous(current: &Installation, journal: &UpdateJournal) -> Installation {
    let mut previous = current.clone();
    previous.plan.package_sha256 = journal.previous_plan_package_sha256.clone();
    previous.release_version = journal.previous_version.clone();
    previous.compose_sha256 = journal.previous_compose_sha256.clone();
    previous.env_sha256 = journal.previous_env_sha256.clone();
    previous.manifest_sha256 = journal.previous_manifest_sha256.clone();
    previous.state = journal.previous_installation_state.clone();
    previous
}

fn installation_for_candidate(current: &Installation, journal: &UpdateJournal) -> Installation {
    let mut candidate = current.clone();
    candidate.plan.package_sha256 = journal.candidate_plan_package_sha256.clone();
    candidate.release_version = journal.candidate_version.clone();
    candidate.compose_sha256 = journal.previous_compose_sha256.clone();
    candidate.env_sha256 = journal.candidate_env_sha256.clone();
    candidate.manifest_sha256 = journal.candidate_manifest_sha256.clone();
    candidate.state = "UPDATING".into();
    candidate
}

fn write_previous_files(
    root: &Path,
    current: &Installation,
    journal: &UpdateJournal,
) -> Result<Installation> {
    write_manifest_bytes(
        root,
        &decode_b64(&journal.previous_manifest_b64)?,
        &journal.previous_manifest_sha256,
    )?;
    let env_bytes =
        rewrite_env_from_disk(root, &journal.previous_app_alias, &journal.previous_version)?;
    ensure!(
        sha256_hex(&env_bytes) == journal.previous_env_sha256,
        "Reconstructed previous environment hash differs"
    );
    registry::write(&root.join(verification::ENV_FILE), &env_bytes)?;
    if journal.previous_history_existed {
        write_history(root, &journal.previous_history)?;
    } else {
        remove_history(root)?;
    }
    let previous = installation_for_previous(current, journal);
    registry::write_json(&root.join("installation.json"), &previous)?;
    Ok(previous)
}

fn write_candidate_files(
    root: &Path,
    current: &Installation,
    journal: &UpdateJournal,
) -> Result<Installation> {
    write_history(root, &journal.candidate_history)?;
    write_manifest_bytes(
        root,
        &decode_b64(&journal.candidate_manifest_b64)?,
        &journal.candidate_manifest_sha256,
    )?;
    let env_bytes =
        rewrite_env_from_disk(root, &journal.candidate_app_alias, &journal.candidate_version)?;
    ensure!(
        sha256_hex(&env_bytes) == journal.candidate_env_sha256,
        "Reconstructed candidate environment hash differs"
    );
    registry::write(&root.join(verification::ENV_FILE), &env_bytes)?;
    let candidate = installation_for_candidate(current, journal);
    registry::write_json(&root.join("installation.json"), &candidate)?;
    Ok(candidate)
}

fn write_installation_journal(root: &Path, journal: &Journal) -> Result<()> {
    registry::write_json(&root.join("journal.json"), journal)?;
    registry::write_json(
        &root.join("resource-inventory.json"),
        &json!({
            "schema_version": 1,
            "deployment_id": journal.deployment_id,
            "daemon_id": journal.daemon_id,
            "owned": journal.owned_resources,
        }),
    )
}

fn journal_path(root: &Path) -> std::path::PathBuf {
    root.join(registry::UPDATE_JOURNAL_FILE)
}

fn save_new_journal(root: &Path, journal: &mut UpdateJournal) -> Result<()> {
    let path = journal_path(root);
    ensure!(
        fs::symlink_metadata(&path).is_err(),
        "An update journal already exists; refusing to overwrite"
    );
    journal.sequence = 1;
    journal.updated_at = Timestamp::now().to_string();
    registry::write_json(&path, journal)
}

fn save_journal(root: &Path, journal: &mut UpdateJournal) -> Result<()> {
    journal.sequence = journal
        .sequence
        .checked_add(1)
        .context("Update journal sequence overflow")?;
    journal.updated_at = Timestamp::now().to_string();
    registry::write_json(&journal_path(root), journal)
}

fn save_phase(root: &Path, journal: &mut UpdateJournal, phase: Phase) -> Result<()> {
    if journal.phase != phase {
        journal.phase = phase;
        save_journal(root, journal)?;
    }
    Ok(())
}

fn remove_journal(root: &Path) -> Result<()> {
    let path = journal_path(root);
    if fs::symlink_metadata(&path).is_ok() {
        registry::no_links(&path)?;
        let metadata = fs::symlink_metadata(&path)?;
        ensure!(metadata.file_type().is_file(), "Update journal is not a regular file");
        fs::remove_file(&path)?;
    }
    Ok(())
}

fn fail_manual(root: &Path, journal: &mut UpdateJournal, reason: impl Into<String>) -> anyhow::Error {
    let reason = reason.into();
    if journal.phase != Phase::ManualRecoveryRequired {
        let _ = save_phase(root, journal, Phase::ManualRecoveryRequired);
    }
    anyhow!("MANUAL_RECOVERY_REQUIRED: {reason}")
}

fn decide_and_persist(
    root: &Path,
    journal: &mut UpdateJournal,
    observed: Observation,
) -> Result<Decision> {
    let decision = decide(journal.phase, observed);
    if decision.next_phase != journal.phase {
        ensure!(
            decision.action == Action::RecordOnly,
            "Transaction model requested an effect without a persisted phase transition"
        );
        save_phase(root, journal, decision.next_phase)?;
    }
    Ok(decision)
}

fn observe_decision(
    placement: Placement,
    health: CandidateHealth,
    prior: bool,
    writers: Writers,
) -> Observation {
    Observation {
        identity_matches: true,
        placement,
        candidate_health: health,
        writers,
        prior_image_available: prior,
    }
}

fn inspect_project_raw(
    d: &Docker,
    installation: &Installation,
    journal: &Journal,
) -> Result<BTreeMap<String, ContainerSnapshot>> {
    let project = &installation.plan.project;
    let listing = d.text(&[
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        &format!("label=com.docker.compose.project={project}"),
    ])?;
    let mut containers = BTreeMap::new();
    for id in listing.lines().map(str::trim).filter(|line| !line.is_empty()) {
        ensure!(
            is_full_container_id(id),
            "Docker reported an invalid project container identity"
        );
        let info = d.json(&["container", "inspect", "--format", "{{json .}}", id])?;
        ensure!(
            info["Id"].as_str() == Some(id),
            "Docker container inspection identity differs"
        );
        let labels = info["Config"]["Labels"]
            .as_object()
            .ok_or_else(|| anyhow!("Project container labels are unavailable"))?;
        let service = labels
            .get("com.docker.compose.service")
            .and_then(Value::as_str)
            .unwrap_or("");
        ensure!(
            labels.get("com.factorix.managed").and_then(Value::as_str) == Some("true")
                && labels.get("com.factorix.instance-id").and_then(Value::as_str)
                    == Some(installation.plan.id.to_string().as_str())
                && labels.get("com.factorix.provisioning-id").and_then(Value::as_str)
                    == Some(journal.operation_id.to_string().as_str())
                && lifecycle::SERVICES.contains(&service),
            "Unrecognized container in project; no destructive action taken"
        );
        let service = service.to_string();
        let snapshot = ContainerSnapshot {
            id: id.to_string(),
            image_id: info["Image"]
                .as_str()
                .filter(|value| !value.is_empty())
                .ok_or_else(|| anyhow!("Container {service} reports no image identity"))?
                .to_string(),
            config_image: info["Config"]["Image"]
                .as_str()
                .unwrap_or("")
                .to_string(),
            release_version: labels
                .get("com.factorix.release-version")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
            running: info["State"]["Running"].as_bool().unwrap_or(false),
            status: info["State"]["Status"]
                .as_str()
                .unwrap_or("")
                .to_string(),
            health: info["State"]["Health"]["Status"]
                .as_str()
                .unwrap_or("")
                .to_string(),
            info,
        };
        ensure!(
            containers.insert(service, snapshot).is_none(),
            "Project contains duplicate service containers"
        );
    }
    Ok(containers)
}

fn verify_site_environment(info: &Value, site: Option<&SiteOverlay>) -> Result<()> {
    let environment = info["Config"]["Env"].as_array();
    let settings = environment.into_iter().flatten().filter_map(Value::as_str);
    let mut relays = settings.clone().filter_map(|value|
        value.strip_prefix("FACTORIX_INTEGRATION_LOOPBACK_RELAYS="));
    let relay = site.and_then(|site| site.local_relay).map(|value| value.to_string());
    ensure!(
        relays.next() == relay.as_deref() && relays.next().is_none(),
        "Application local relay changed"
    );
    if relay.is_some() {
        let ports = &info["HostConfig"]["PortBindings"];
        ensure!(
            ["8080/tcp", "8443/tcp"].iter().all(|port| {
                ports[*port].as_array().is_some_and(|bindings|
                    bindings.len() == 1 && bindings[0]["HostIp"] == "127.0.0.1")
            }),
            "Application local relay requires loopback port bindings"
        );
    }
    if let Some(endpoints) = site.and_then(|site| site.bridge.ot_endpoints.as_deref()) {
        let mut configured = settings.filter_map(|value| value.strip_prefix("FACTORIX_OT_ALLOWLIST="));
        ensure!(
            configured.next() == Some(endpoints) && configured.next().is_none(),
            "Application site endpoints changed"
        );
    }
    Ok(())
}

fn verify_project_network(
    d: &Docker,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    containers: &BTreeMap<String, ContainerSnapshot>,
) -> Result<()> {
    let name = format!("{}-net", installation.plan.project);
    let listed = d.text(&["network", "ls", "--format", "{{.Name}}"])?;
    ensure!(
        listed.lines().any(|line| line == name),
        "Managed application network is missing"
    );
    let network = d.json(&["network", "inspect", "--format", "{{json .}}", &name])?;
    let network_id = network["Id"]
        .as_str()
        .filter(|value| !value.is_empty())
        .ok_or_else(|| anyhow!("Managed application network reports no identity"))?;
    ensure!(
        journal.owned_resources.get(&name).map(String::as_str) == Some(network_id),
        "Managed application network identity differs from the installation record"
    );
    ensure!(
        network["Labels"]["com.factorix.managed"] == "true"
            && network["Labels"]["com.factorix.instance-id"]
                == installation.plan.id.to_string(),
        "Managed application network ownership labels differ"
    );
    let expected: BTreeSet<&str> = containers.values().map(|c| c.id.as_str()).collect();
    let attached: BTreeSet<&str> = network["Containers"]
        .as_object()
        .ok_or_else(|| anyhow!("Managed application network endpoint list is unavailable"))?
        .keys()
        .map(String::as_str)
        .collect();
    ensure!(
        attached == expected,
        "Managed application network has an unexpected endpoint"
    );
    let site = d.site_overlay(root, &installation.plan.project, Some(&network))?;
    for (service, container) in containers {
        let networks = container.info["NetworkSettings"]["Networks"]
            .as_object()
            .ok_or_else(|| anyhow!("Container network state is unavailable"))?;
        ensure!(
            networks.len() == 1 + usize::from(service == "app" && site.is_some())
                && networks.get(&name).is_some_and(|endpoint| {
                    endpoint["NetworkID"].as_str() == Some(network_id)
                }),
            "Project container is attached to an unexpected network"
        );
        if service == "app" {
            verify_site_environment(&container.info, site.as_ref())?;
        }
        if let Some(site) = site.as_ref().filter(|_| service == "app") {
            let site = &site.bridge;
            let endpoint = networks.get(&site.name).context("Site bridge is missing")?;
            ensure!(endpoint["NetworkID"] == site.id && endpoint["Aliases"].as_array()
                .is_some_and(|aliases| aliases.iter().any(|a| a == &site.alias)),
                "Application site bridge or alias changed");
        }
    }
    Ok(())
}

fn observe_placement(
    d: &Docker,
    installation: &Installation,
    journal: &Journal,
    update: &UpdateJournal,
    previous_manifest: &Manifest,
    candidate_manifest: &Manifest,
) -> Result<ObservedPlacement> {
    let containers = inspect_project_raw(d, installation, journal)?;
    for service in DATA_SERVICES {
        let container = containers
            .get(service)
            .ok_or_else(|| anyhow!("Managed data service {service} is missing"))?;
        ensure!(
            update
                .previous_data_containers
                .get(service)
                .map(String::as_str)
                == Some(container.id.as_str()),
            "Managed data container identity changed for {service}"
        );
        let approved = previous_manifest
            .images
            .get(service)
            .ok_or_else(|| anyhow!("Installed manifest has no {service} image"))?;
        ensure!(
            approved.matches_engine_id(&container.image_id),
            "Managed data service {service} image differs from the installed release"
        );
        ensure!(
            update.candidate_history.contains(&container.release_version),
            "Managed data service {service} carries an unrecognized release label"
        );
    }
    ensure!(
        containers.len() <= 4,
        "Project contains an unexpected number of service containers"
    );
    let app = containers.get("app").cloned();
    let placement = match &app {
        None => {
            ensure!(
                containers.len() == DATA_SERVICES.len(),
                "Project inventory is incomplete"
            );
            Placement::Absent
        }
        Some(container) => {
            ensure!(
                containers.len() == 4,
                "Project inventory is incomplete"
            );
            let previous_image = previous_manifest
                .images
                .get("app")
                .ok_or_else(|| anyhow!("Installed manifest has no app image"))?;
            let candidate_image = candidate_manifest
                .images
                .get("app")
                .ok_or_else(|| anyhow!("Candidate manifest has no app image"))?;
            let matches_previous = previous_image.matches_engine_id(&container.image_id)
                && container.config_image == previous_image.alias
                && container.release_version == update.previous_version;
            let matches_candidate = candidate_image.matches_engine_id(&container.image_id)
                && container.config_image == candidate_image.alias
                && container.release_version == update.candidate_version;
            if matches_previous && !matches_candidate {
                Placement::Previous
            } else if matches_candidate && !matches_previous {
                Placement::Candidate
            } else {
                Placement::UnknownOrMultiple
            }
        }
    };
    Ok(ObservedPlacement {
        placement,
        app,
        containers,
    })
}

fn prior_image_available(
    d: &Docker,
    journal: &UpdateJournal,
    previous_manifest: &Manifest,
) -> Result<bool> {
    let approved = previous_manifest
        .images
        .get("app")
        .ok_or_else(|| anyhow!("Installed manifest has no app image"))?;
    Ok(d
        .image_id(&journal.previous_app_alias)?
        .is_some_and(|id| approved.matches_engine_id(&id)))
}

fn check_previous_exit(state: &Value) -> Result<()> {
    ensure!(state["Running"] == false && state["Status"] == "exited"
        && state["OOMKilled"] == false && state["ExitCode"].as_i64() == Some(0),
        "Previous application did not exit cleanly; update refused");
    Ok(())
}

#[test]
fn previous_application_must_exit_cleanly_before_replacement() {
    let mut state = json!({"Running":false, "Status":"exited", "OOMKilled":false, "ExitCode":0});
    check_previous_exit(&state).unwrap();
    for value in [json!(137), json!(143), json!(23), Value::Null] {
        state["ExitCode"] = value;
        assert!(check_previous_exit(&state).is_err());
    }
    state["ExitCode"] = json!(0);
    state["OOMKilled"] = json!(true);
    assert!(check_previous_exit(&state).is_err());
}

fn stop_app_gracefully(d: &Docker, app_id: &str) -> Result<()> {
    let before = d.json(&["container", "inspect", "--format", "{{json .}}", app_id])?;
    ensure!(
        before["Id"].as_str() == Some(app_id),
        "Application container identity differs before stop"
    );
    if before["State"]["Running"].as_bool().unwrap_or(false) {
        d.check_identity()?;
        let _stop_result = d.run(&["stop", "--time", "25", app_id], None, 50);
        d.check_identity()?;
        let after = d.json(&["container", "inspect", "--format", "{{json .}}", app_id])?;
        ensure!(
            after["Id"].as_str() == Some(app_id) && after["State"]["Running"] == false,
            "Application container did not stop; no replacement was attempted"
        );
        ensure!(
            matches!(after["State"]["Status"].as_str(), Some("exited" | "created")),
            "Application container stopped but did not reach an exited state"
        );
    } else {
        ensure!(
            matches!(before["State"]["Status"].as_str(), Some("exited" | "created")),
            "Application container is in an unexpected state before replacement"
        );
    }
    Ok(())
}

fn ensure_candidate_alias(
    d: &Docker,
    app_alias: &str,
    engine_id: &str,
    candidate_manifest: &Manifest,
) -> Result<()> {
    let app = candidate_manifest
        .images
        .get("app")
        .ok_or_else(|| anyhow!("Candidate manifest has no app image"))?;
    ensure!(
        app.alias == app_alias,
        "Candidate application alias differs from the manifest"
    );
    if let Some(existing) = d.image_id(app_alias)? {
        ensure!(
            app.matches_engine_id(&existing),
            "Candidate app image alias already resolves to a different image"
        );
        return Ok(());
    }
    d.check_identity()?;
    d.run(&["image", "tag", engine_id, app_alias], None, 30)?;
    d.check_identity()?;
    let resolved = d
        .image_id(app_alias)?
        .ok_or_else(|| anyhow!("Candidate app image alias is missing after tagging"))?;
    ensure!(
        app.matches_engine_id(&resolved),
        "Candidate app image alias did not resolve to the staged candidate image"
    );
    Ok(())
}

// The mount is read-only inside the app. Atomic host writes survive a power loss.
// On restart, only forward recovery after CommitIntent can open the candidate.
fn gate_held(root: &Path, version: &str) -> Result<bool> {
    let mode = root.join("update-control/mode");
    registry::no_links(&mode)?;
    let meta = fs::symlink_metadata(&mode)?;
    ensure!(meta.is_file() && meta.len() <= 128, "Invalid update control file");
    let raw = fs::read(&mode)?;
    if raw == b"run\n" {
        return Ok(false);
    }
    ensure!(raw == format!("hold:{version}\n").as_bytes(), "Unexpected update control state");
    Ok(true)
}

fn set_gate(root: &Path, version: &str, hold: bool) -> Result<()> {
    if gate_held(root, version)? != hold {
        let next = if hold { format!("hold:{version}\n") } else { "run\n".into() };
        registry::write(&root.join("update-control/mode"), next.as_bytes())?;
    }
    ensure!(gate_held(root, version)? == hold, "Could not persist the update gate");
    Ok(())
}

fn verify_release(
    d: &Docker,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    expected: &Manifest,
) -> Result<Value> {
    let preflight = gate_held(root, &expected.version)?;
    let installed = lifecycle::manifest(root, installation)?;
    ensure!(&installed == expected, "Installed manifest does not match the expected release");
    lifecycle::inspect_installed_containers(d, root, installation, journal, &installed)?;
    crate::verification::verify_runtime_mode(
        d, root, &installation.plan.project, &installed, &installation.plan.url, preflight,
    )
}

fn verify_candidate_bounded(
    d: &Docker,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    manifest: &Manifest,
    verify: VerifyRelease<'_>,
) -> Result<Value> {
    // A successful gate probe is not evidence that the HTTP listeners are ready.
    // Retry only the runtime verifier's explicit pending result. Identity errors
    // and changes to the write fence are terminal, even during cold startup.
    let preflight = gate_held(root, &manifest.version)?;
    for attempt in 0..30 {
        if attempt > 0 && !cfg!(test) {
            std::thread::sleep(Duration::from_secs(2));
        }
        ensure!(
            gate_held(root, &manifest.version)? == preflight,
            "Application write gate changed during verification"
        );
        let out = verify(d, root, installation, journal, manifest)?;
        ensure!(
            out["version"].as_str() == Some(manifest.version.as_str()),
            "Verified release version differs from the expected manifest"
        );
        ensure!(
            out["source_commit"].as_str() == Some(manifest.source_commit.as_str()),
            "Verified release source commit differs from the expected manifest"
        );
        let observed = &out["observed_alembic_head"];
        let pending = out["state"] == "VERIFICATION_INCOMPLETE";
        ensure!(
            out["alembic_head"].as_str() == Some(manifest.alembic_head.as_str())
                && ((pending && observed.is_null())
                    || observed.as_str() == Some(manifest.alembic_head.as_str())),
            "Verified database schema head differs from the expected manifest"
        );
        if pending {
            continue;
        }
        ensure!(
            if preflight {
                out["state"] == "CANDIDATE_PREFLIGHT"
            } else {
                matches!(out["state"].as_str(), Some("READY" | "AWAITING_FIRST_RUN"))
            },
            "Verified release is not healthy: {}",
            out["state"]
        );
        return Ok(out);
    }
    bail!("Application readiness did not complete after 30 verification attempts")
}

fn prepare_apply(
    d: &Docker,
    _registry: &Registry,
    id: Uuid,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    target_value: &Value,
) -> Result<Prepared> {
    verify_staged_target(target_value)?;
    let target: TargetFacts = serde_json::from_value(target_value.clone())
        .context("Staged update target JSON is malformed")?;
    ensure!(
        matches!(installation.state.as_str(), "READY" | "AWAITING_FIRST_RUN"),
        "Installation state {} is not eligible for an app-only update",
        installation.state
    );
    ensure!(
        installation.plan.daemon_id == d.id,
        "Installation belongs to another Docker daemon"
    );
    d.check_identity()?;
    ensure!(
        journal.kind == "install"
            && journal.state == "COMPLETE"
            && !journal.intended_resources.contains_key("compose-up"),
        "Installation is not a completed install; app-only update refused"
    );
    ensure!(
        journal.deployment_id == id && journal.daemon_id == d.id,
        "Installation journal identity differs"
    );
    for service in lifecycle::SERVICES {
        let recorded = journal
            .owned_resources
            .get(&format!("container:{service}"))
            .ok_or_else(|| anyhow!("Completed installation has no container record for {service}"))?;
        ensure!(
            is_full_container_id(recorded),
            "Recorded container identity for {service} is not a full immutable ID"
        );
    }
    let previous_manifest = lifecycle::manifest(root, installation)?;
    previous_manifest.validate()?;
    ensure!(
        previous_manifest.schema_version == 2 && previous_manifest.is_online(),
        "App-only OTA update requires an online schema 2 installation"
    );
    ensure!(
        previous_manifest.version == installation.release_version,
        "Installed manifest version differs from the installation record"
    );
    let previous_manifest_path = root.join("release-manifest.json");
    registry::no_links(&previous_manifest_path)?;
    let previous_manifest_bytes = fs::read(&previous_manifest_path)?;
    ensure!(
        sha256_hex(&previous_manifest_bytes) == installation.manifest_sha256,
        "Installed release manifest hash differs"
    );
    validate_target(&target, installation, &previous_manifest)?;
    let previous_app = previous_manifest
        .images
        .get("app")
        .ok_or_else(|| anyhow!("Installed manifest has no application image"))?;
    ensure!(
        previous_app.alias != target.app_image.alias,
        "Candidate application alias would overwrite the retained previous alias"
    );
    ensure!(
        target.app_image.reference.is_empty() || target.app_image.reference == target.app_image.alias,
        "Staged application alias and reference differ"
    );
    let mut candidate_manifest = previous_manifest.clone();
    candidate_manifest.version = target.release_version.clone();
    candidate_manifest.source_commit = target.source_commit.clone();
    candidate_manifest.alembic_head = target.alembic_head.clone();
    candidate_manifest.images.insert(
        "app".to_string(),
        verification::Image {
            alias: target.app_image.alias.clone(),
            image_id: target.app_image.config_identity.clone(),
            manifest_digest: Some(target.app_image.manifest_digest.clone()),
        },
    );
    candidate_manifest.validate()?;
    target.dependencies.require_matches(&candidate_manifest)?;
    let candidate_manifest_bytes =
        serde_json::to_vec_pretty(&candidate_manifest).context("Could not serialize candidate manifest")?;
    // Candidate image must already be in the local Docker cache from the verified stage step.
    let signed_reference = format!(
        "{}@{}",
        target.remote_repository, target.app_image.manifest_digest
    );
    let staged_image = d
        .inspect_image(&signed_reference)?
        .ok_or_else(|| anyhow!("Staged candidate image is not present in the local Docker cache"))?;
    ensure!(
        staged_image["Os"] == "linux" && staged_image["Architecture"] == "amd64",
        "Staged candidate image is not linux/amd64"
    );
    ensure!(
        staged_image["Id"].as_str() == Some(target.app_image.engine_id.as_str()),
        "Staged candidate image identity differs from the target"
    );
    ensure!(
        staged_image["RepoDigests"].as_array().is_some_and(|digests| {
            digests
                .iter()
                .any(|digest| digest.as_str() == Some(signed_reference.as_str()))
        }),
        "Staged candidate image does not report the exact signed repository digest"
    );
    let labels = staged_image["Config"]["Labels"]
        .as_object()
        .ok_or_else(|| anyhow!("Staged candidate image has no configuration labels"))?;
    let label = |name: &str| labels.get(name).and_then(Value::as_str);
    ensure!(
        label("com.factorix.product") == Some("FactoriX")
            && label("org.opencontainers.image.version") == Some(target.release_version.as_str())
            && label("org.opencontainers.image.revision") == Some(target.source_commit.as_str()),
        "Staged candidate image labels do not match the target release"
    );
    if let Some(existing) = d.image_id(&target.app_image.alias)? {
        ensure!(
            candidate_manifest
                .images
                .get("app")
                .is_some_and(|image| image.matches_engine_id(&existing)),
            "Candidate app image alias already resolves to a different image"
        );
    }
    let previous_alias_id = d
        .image_id(&previous_app.alias)?
        .ok_or_else(|| anyhow!("Previous application image alias is missing from Docker cache"))?;
    ensure!(
        previous_app.matches_engine_id(&previous_alias_id),
        "Previous application image alias does not resolve to the installed app image"
    );

    // Validate the complete owned inventory before any write or stop.
    let observed = lifecycle::inspect_installed_containers(
        d,
        root,
        installation,
        journal,
        &previous_manifest,
    )?;
    ensure!(
        observed.len() == lifecycle::SERVICES.len(),
        "Expected four owned service containers"
    );
    let raw = inspect_project_raw(d, installation, journal)?;
    ensure!(raw.len() == 4, "Expected four project containers");
    verify_project_network(d, root, installation, journal, &raw)?;
    // Storage containers keep their creation label across application-only upgrades.
    // Only previously recorded releases are eligible, never the pending target.
    let previous_history_existed = fs::symlink_metadata(
        root.join(verification::RELEASE_VERSIONS_FILE),
    )
    .is_ok();
    let previous_history_set =
        verification::allowed_data_release_versions(root, &installation.release_version)?;
    ensure!(
        previous_history_set.contains(&installation.release_version),
        "Release version history does not contain the installed release"
    );
    let mut previous_data_containers = BTreeMap::new();
    for service in DATA_SERVICES {
        let snapshot = raw
            .get(service)
            .ok_or_else(|| anyhow!("Managed data service {service} is missing"))?;
        let (expected_id, expected_image_id) = observed
            .get(service)
            .ok_or_else(|| anyhow!("Managed service {service} is missing from inspection"))?;
        ensure!(
            &snapshot.id == expected_id
                && &snapshot.image_id == expected_image_id
                && journal.owned_resources.get(&format!("container:{service}"))
                    == Some(&snapshot.id),
            "Managed data service {service} identity differs from recorded inventory"
        );
        let approved = previous_manifest
            .images
            .get(service)
            .ok_or_else(|| anyhow!("Installed manifest has no {service} image"))?;
        ensure!(
            approved.matches_engine_id(&snapshot.image_id),
            "Managed data service {service} image differs from installed manifest"
        );
        ensure!(
            previous_history_set.contains(&snapshot.release_version),
            "Managed data service {service} label is outside the recorded release history"
        );
        ensure!(
            snapshot.healthy(),
            "Managed data service {service} is not running and healthy"
        );
        previous_data_containers.insert(service.to_string(), snapshot.id.clone());
    }
    let app_snapshot = raw
        .get("app")
        .ok_or_else(|| anyhow!("Managed application container is missing"))?;
    let (app_id, app_image_id) = observed
        .get("app")
        .ok_or_else(|| anyhow!("Managed application container is missing from inspection"))?;
    ensure!(
        &app_snapshot.id == app_id
            && &app_snapshot.image_id == app_image_id
            && journal.owned_resources.get("container:app") == Some(&app_snapshot.id),
        "Managed application container identity differs from recorded inventory"
    );
    ensure!(
        app_snapshot.config_image == previous_app.alias
            && app_snapshot.release_version == installation.release_version
            && previous_app.matches_engine_id(&app_snapshot.image_id),
        "Managed application container does not match the installed release"
    );
    ensure!(
        app_snapshot.healthy(),
        "Managed application container must be running and healthy before an app-only update"
    );
    let previous_history: Vec<String> = previous_history_set.iter().cloned().collect();
    let mut candidate_history_set = previous_history_set;
    candidate_history_set.insert(target.release_version.clone());
    let candidate_history: Vec<String> = candidate_history_set.into_iter().collect();
    let candidate_env_bytes = rewrite_env_from_disk(
        root,
        &target.app_image.alias,
        &target.release_version,
    )?;
    let candidate_env_sha256 = sha256_hex(&candidate_env_bytes);
    Ok(Prepared {
        target,
        previous_manifest,
        previous_manifest_bytes,
        candidate_manifest,
        candidate_manifest_bytes,
        candidate_env_sha256,
        previous_app_engine_id: app_snapshot.image_id.clone(),
        previous_app_container_id: app_snapshot.id.clone(),
        previous_data_containers,
        previous_history_existed,
        previous_history,
        candidate_history,
    })
}

fn create_journal(
    installation: &Installation,
    journal: &Journal,
    target_value: &Value,
    prepared: &Prepared,
) -> Result<UpdateJournal> {
    let previous_app = prepared
        .previous_manifest
        .images
        .get("app")
        .ok_or_else(|| anyhow!("Installed manifest has no app image"))?;
    let target_sha256 = sha256_hex(
        &serde_json::to_vec(target_value).context("Could not serialize staged update target")?,
    );
    let mut candidate_plan = installation.plan.clone();
    candidate_plan.package_sha256 = prepared.target.package.package_fingerprint.clone();
    let candidate_plan_hash = candidate_plan.fingerprint()?;
    let now = Timestamp::now().to_string();
    Ok(UpdateJournal {
        schema_version: JOURNAL_SCHEMA_VERSION,
        operation_id: Uuid::new_v4(),
        instance_id: installation.plan.id,
        daemon_id: installation.plan.daemon_id.clone(),
        project: installation.plan.project.clone(),
        provisioning_id: journal.operation_id,
        plan_id: prepared.target.plan_id.clone(),
        release_id: prepared.target.release_id.clone(),
        target_sha256,
        previous_version: installation.release_version.clone(),
        candidate_version: prepared.target.release_version.clone(),
        source_commit: prepared.target.source_commit.clone(),
        alembic_head: prepared.target.alembic_head.clone(),
        previous_plan_package_sha256: installation.plan.package_sha256.clone(),
        previous_plan_hash: journal.plan_hash.clone(),
        candidate_plan_package_sha256: prepared.target.package.package_fingerprint.clone(),
        candidate_plan_hash,
        previous_app_alias: previous_app.alias.clone(),
        previous_app_image_id: previous_app.image_id.clone(),
        previous_app_manifest_digest: previous_app.manifest_digest.clone(),
        previous_app_engine_id: prepared.previous_app_engine_id.clone(),
        previous_app_container_id: prepared.previous_app_container_id.clone(),
        candidate_app_alias: prepared.target.app_image.alias.clone(),
        candidate_app_image_id: prepared.target.app_image.config_identity.clone(),
        candidate_app_manifest_digest: prepared.target.app_image.manifest_digest.clone(),
        candidate_app_engine_id: prepared.target.app_image.engine_id.clone(),
        candidate_app_container_id: None,
        previous_app_was_running: true,
        previous_data_containers: prepared.previous_data_containers.clone(),
        previous_manifest_b64: encode_b64(&prepared.previous_manifest_bytes),
        candidate_manifest_b64: encode_b64(&prepared.candidate_manifest_bytes),
        previous_manifest_sha256: installation.manifest_sha256.clone(),
        candidate_manifest_sha256: sha256_hex(&prepared.candidate_manifest_bytes),
        previous_env_sha256: installation.env_sha256.clone(),
        candidate_env_sha256: prepared.candidate_env_sha256.clone(),
        previous_compose_sha256: installation.compose_sha256.clone(),
        previous_installation_state: installation.state.clone(),
        previous_history_existed: prepared.previous_history_existed,
        previous_history: prepared.previous_history.clone(),
        candidate_history: prepared.candidate_history.clone(),
        target_json: target_value.clone(),
        phase: Phase::Staged,
        sequence: 0,
        created_at: now.clone(),
        updated_at: now,
    })
}

fn start_and_verify_candidate(
    d: &Docker,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    update: &mut UpdateJournal,
    prepared: &Prepared,
    verify: VerifyRelease<'_>,
) -> Result<Value> {
    d.check_identity()?;
    d.compose(
        root,
        &installation.plan.project,
        APP_COMPOSE_ARGS,
        150,
    )
    .context("Candidate app-only Compose start failed")?;
    d.check_identity()?;
    let observed = observe_placement(
        d,
        installation,
        journal,
        update,
        &prepared.previous_manifest,
        &prepared.candidate_manifest,
    )?;
    ensure!(
        observed.placement == Placement::Candidate,
        "Candidate application container was not placed"
    );
    let app = observed
        .app
        .as_ref()
        .ok_or_else(|| anyhow!("Candidate application container is missing"))?;
    ensure!(
        app.healthy(),
        "Candidate application container is not running and healthy"
    );
    verify_project_network(d, root, installation, journal, &observed.containers)?;
    let mut candidate_journal = journal.clone();
    candidate_journal.plan_hash = update.candidate_plan_hash.clone();
    candidate_journal
        .owned_resources
        .insert("container:app".into(), app.id.clone());
    write_installation_journal(root, &candidate_journal)?;
    update.candidate_app_container_id = Some(app.id.clone());
    save_journal(root, update)?;
    let candidate_installation = installation_for_candidate(installation, update);
    let verify_out = verify_candidate_bounded(
        d,
        root,
        &candidate_installation,
        &candidate_journal,
        &prepared.candidate_manifest,
        verify,
    )?;
    Ok(verify_out)
}

fn rollback_to_previous(
    d: &Docker,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    update: &mut UpdateJournal,
    previous_manifest: &Manifest,
    candidate_manifest: &Manifest,
    verify: VerifyRelease<'_>,
) -> Result<Value> {
    if !prior_image_available(d, update, previous_manifest)? {
        bail!("Previous application image alias is no longer verifiable in Docker cache");
    }
    let current = observe_placement(
        d,
        installation,
        journal,
        update,
        previous_manifest,
        candidate_manifest,
    )?;
    if current.placement == Placement::UnknownOrMultiple {
        bail!("Observed project inventory is ambiguous during rollback");
    }
    if let Some(app) = current.app.as_ref() {
        if app.running {
            stop_app_gracefully(d, &app.id)?;
        }
    }
    if current.placement == Placement::Candidate {
        ensure!(gate_held(root, &update.candidate_version)?, "Candidate write fence changed");
    }
    // Candidate has been stopped and its placement checked before permitting the old app to start.
    set_gate(root, &update.candidate_version, false)?;
    let previous_installation = write_previous_files(root, installation, update)?;
    d.check_identity()?;
    d.compose(
        root,
        &installation.plan.project,
        APP_COMPOSE_ARGS,
        150,
    )
    .context("Previous app-only Compose restore failed")?;
    d.check_identity()?;
    let restored = observe_placement(
        d,
        installation,
        journal,
        update,
        previous_manifest,
        candidate_manifest,
    )?;
    ensure!(
        restored.placement == Placement::Previous,
        "Previous application container was not restored"
    );
    let app = restored
        .app
        .as_ref()
        .ok_or_else(|| anyhow!("Restored previous application container is missing"))?;
    ensure!(
        app.healthy(),
        "Restored previous application container is not running and healthy"
    );
    verify_project_network(d, root, installation, journal, &restored.containers)?;
    let mut previous_journal = journal.clone();
    previous_journal.plan_hash = update.previous_plan_hash.clone();
    previous_journal
        .owned_resources
        .insert("container:app".into(), app.id.clone());
    write_installation_journal(root, &previous_journal)?;
    let verify_out = verify_candidate_bounded(
        d,
        root,
        &previous_installation,
        &previous_journal,
        previous_manifest,
        verify,
    )?;
    Ok(verify_out)
}

fn rollback_transaction(
    d: &Docker,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    update: &mut UpdateJournal,
    previous_manifest: &Manifest,
    candidate_manifest: &Manifest,
    verify: VerifyRelease<'_>,
    reason: impl Into<String>,
) -> Result<Value> {
    let reason = reason.into();
    // Fence the application before recording rollback intent.
    let observed = observe_placement(
        d,
        installation,
        journal,
        update,
        previous_manifest,
        candidate_manifest,
    )
    .map_err(|error| fail_manual(root, update, format!("Rollback observation failed: {error:#}")))?;
    if observed.placement == Placement::UnknownOrMultiple {
        return Err(fail_manual(
            root,
            update,
            "Rollback refused because project placement is ambiguous",
        ));
    }
    // Stopping a candidate now cannot undo writes it may have made before a crash.
    // A missing or open gate is not evidence that the candidate remained quiescent.
    let writers = match observed.placement {
        Placement::Candidate if !matches!(gate_held(root, &update.candidate_version), Ok(true)) => {
            Writers::MayWriteOrUnknown
        }
        _ => Writers::Fenced,
    };
    if writers == Writers::MayWriteOrUnknown {
        return Err(fail_manual(root, update, "Candidate write fence cannot be confirmed"));
    }
    if let Some(app) = observed.app.as_ref() {
        if app.running {
            stop_app_gracefully(d, &app.id)
                .map_err(|error| fail_manual(root, update, format!("Rollback stop failed: {error:#}")))?;
        }
    }
    let prior = prior_image_available(d, update, previous_manifest)
        .map_err(|error| fail_manual(root, update, format!("Prior image check failed: {error:#}")))?;
    let health = CandidateHealth::Failed;
    let observation = observe_decision(observed.placement, health, prior, writers);
    if update.phase != Phase::RollbackIntent {
        let decision = decide_and_persist(root, update, observation)
            .map_err(|error| fail_manual(root, update, format!("Rollback intent persistence failed: {error:#}")))?;
        if decision.action == Action::RequireManualRecovery
            || decision.next_phase != Phase::RollbackIntent
            || decision.action != Action::RecordOnly
        {
            return Err(fail_manual(
                root,
                update,
                "Transaction model refused automatic rollback",
            ));
        }
    }
    let verify_out = rollback_to_previous(
        d,
        root,
        installation,
        journal,
        update,
        previous_manifest,
        candidate_manifest,
        verify,
    )
    .map_err(|error| fail_manual(root, update, format!("Rollback restore failed: {error:#}")))?;
    let rolled_back_observation = observe_decision(Placement::Previous, CandidateHealth::Unknown, true, Writers::Fenced);
    let decision = decide_and_persist(root, update, rolled_back_observation)
        .map_err(|error| fail_manual(root, update, format!("Rollback finalization failed: {error:#}")))?;
    if decision.next_phase != Phase::RolledBack || decision.action != Action::RecordOnly {
        return Err(fail_manual(
            root,
            update,
            "Transaction model did not record RolledBack",
        ));
    }
    let done = decide(update.phase, rolled_back_observation);
    if done.action != Action::Done {
        return Err(fail_manual(
            root,
            update,
            "Rollback did not reach a terminal done state",
        ));
    }
    remove_journal(root)
        .map_err(|error| fail_manual(root, update, format!("Update journal cleanup failed: {error:#}")))?;
    Ok(json!({
        "schema_version": 1,
        "status": "ROLLED_BACK",
        "state": "ROLLED_BACK",
        "rolled_back": true,
        "instance": update.instance_id,
        "from_version": update.previous_version,
        "to_version": update.candidate_version,
        "restored_version": update.previous_version,
        "verified_state": verify_out["state"],
        "reason": reason,
        "volumes_preserved": lifecycle::VOLUMES,
    }))
}

fn apply_with(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    target: &Value,
    verify: VerifyRelease<'_>,
    promote: PromoteBaseline<'_>,
) -> Result<Value> {
    verify_staged_target(target)?;
    let _daemon = r.lock("local-daemon")?;
    let _instance = r.lock(&id.to_string())?;
    let root = r.instance(id);
    if journal_path(&root).exists() {
        reconcile_locked(d, r, id, verify, promote)?;
    }
    let (installation, journal) = crate::installation::current(d, r, id)?;
    ensure!(!gate_held(&root, &installation.release_version)?, "Unexpected pending writer gate");
    let prepared = prepare_apply(d, r, id, &root, &installation, &journal, target)
        .context("Application update preflight failed")?;
    let mut update = create_journal(&installation, &journal, target, &prepared)?;
    save_new_journal(&root, &mut update)?;

    let app_id = prepared.previous_app_container_id.clone();
    if let Err(error) = stop_app_gracefully(d, &app_id) {
        // No replacement file or container mutation has happened yet. Cancel cleanly if
        // the app is still on the previous healthy placement.
        let observed = observe_placement(
            d,
            &installation,
            &journal,
            &update,
            &prepared.previous_manifest,
            &prepared.candidate_manifest,
        );
        match observed {
            Ok(observed)
                if observed.placement == Placement::Previous
                    && observed
                        .app
                        .as_ref()
                        .is_some_and(|app| app.running && app.healthy()) =>
            {
                let _ = remove_journal(&root);
                return Err(error.context("Application stop failed before replacement"));
            }
            _ => {
                return Err(fail_manual(&root, &mut update, "Application stop failed").context(
                    "Application stop failed before replacement",
                ));
            }
        }
    }

    let exited = d.json(&["container", "inspect", "--format", "{{json .}}", &app_id])?;
    if exited["Id"].as_str() != Some(&app_id) || check_previous_exit(&exited["State"]).is_err() {
        // Leave Staged for reconciliation: no candidate file has been applied yet.
        reconcile_locked(d, r, id, verify, promote)
            .context("MANUAL_RECOVERY_REQUIRED: could not restart the previous app after a failed stop")?;
        bail!("Previous application exited abnormally; replacement cancelled");
    }
    let observation = observe_decision(Placement::Previous, CandidateHealth::Unknown, true, Writers::Fenced);
    let stopped = match observe_placement(
        d,
        &installation,
        &journal,
        &update,
        &prepared.previous_manifest,
        &prepared.candidate_manifest,
    ) {
        Ok(stopped) if stopped.placement == Placement::Previous => stopped,
        Ok(_) => {
            return Err(fail_manual(
                &root,
                &mut update,
                "Application placement changed after stop",
            ))
        }
        Err(error) => {
            return Err(fail_manual(
                &root,
                &mut update,
                format!("Inventory inspection failed after stop: {error:#}"),
            ))
        }
    };
    if !stopped
        .app
        .as_ref()
        .is_some_and(|app| !app.running && matches!(app.status.as_str(), "exited" | "created"))
    {
        return Err(fail_manual(
            &root,
            &mut update,
            "Application exit was not verified after stop",
        ));
    }
    let decision = decide_and_persist(&root, &mut update, observation)?;
    if decision.next_phase != Phase::ReplacementIntent || decision.action != Action::RecordOnly {
        return Err(fail_manual(
            &root,
            &mut update,
            "Transaction model did not record ReplacementIntent",
        ));
    }
    let replace = decide(update.phase, observation);
    if replace.action != Action::ReplaceOnlyApp {
        return Err(fail_manual(
            &root,
            &mut update,
            "Transaction model did not authorize app replacement",
        ));
    }

    let replacement = (|| -> Result<Value> {
        ensure_candidate_alias(
            d,
            &prepared.target.app_image.alias,
            &prepared.target.app_image.engine_id,
            &prepared.candidate_manifest,
        )?;
        set_gate(&root, &update.candidate_version, true)?;
        let candidate_installation =
            write_candidate_files(&root, &installation, &update)?;
        ensure!(
            candidate_installation.release_version == prepared.target.release_version,
            "Candidate installation record was not written"
        );
        start_and_verify_candidate(
            d,
            &root,
            &installation,
            &journal,
            &mut update,
            &prepared,
            verify,
        )
    })();

    let preflight = match replacement {
        Ok(out) => out,
        Err(error) => {
            return rollback_transaction(
                d,
                &root,
                &installation,
                &journal,
                &mut update,
                &prepared.previous_manifest,
                &prepared.candidate_manifest,
                verify,
                format!("{error:#}"),
            );
        }
    };

    ensure!(preflight["state"] == "CANDIDATE_PREFLIGHT"
        && gate_held(&root, &update.candidate_version)?, "Candidate was not held for commit");

    let healthy_observation =
        observe_decision(Placement::Candidate, CandidateHealth::Healthy, true, Writers::Fenced);
    let decision = decide_and_persist(&root, &mut update, healthy_observation)?;
    if decision.next_phase != Phase::CandidateVerified || decision.action != Action::RecordOnly {
        return Err(fail_manual(
            &root,
            &mut update,
            "Transaction model did not record CandidateVerified",
        ));
    }
    let decision = decide_and_persist(&root, &mut update, healthy_observation)?;
    if decision.next_phase != Phase::CommitIntent || decision.action != Action::RecordOnly {
        return Err(fail_manual(
            &root,
            &mut update,
            "Transaction model did not record CommitIntent",
        ));
    }
    let decision = decide_and_persist(&root, &mut update, healthy_observation)?;
    if decision.action != Action::FinishCommitForward || decision.next_phase != Phase::CommitIntent {
        return Err(fail_manual(
            &root,
            &mut update,
            "Transaction model refused forward commit",
        ));
    }
    // CommitIntent is durable. No automatic rollback is allowed once writes can resume.
    set_gate(&root, &update.candidate_version, false)?;
    let mut final_installation = installation_for_candidate(&installation, &update);
    let candidate_journal: Journal = registry::read_json(&root.join("journal.json"))?;
    let verify_out = verify_candidate_bounded(
        d, &root, &final_installation, &candidate_journal, &prepared.candidate_manifest, verify,
    )?;
    final_installation.state = verify_out["state"].as_str().context("Missing live state")?.to_owned();
    registry::write_json(&root.join("installation.json"), &final_installation)?;
    save_phase(&root, &mut update, Phase::Committed)?;
    promote(d, r, id, target)
        .context("Committed update baseline promotion failed; startup reconciliation will retry")?;
    remove_journal(&root)?;
    Ok(json!({
        "schema_version": 1,
        "status": "COMMITTED",
        "instance": id,
        "from_version": prepared.previous_manifest.version,
        "to_version": prepared.target.release_version,
        "source_commit": prepared.target.source_commit,
        "app_alias": prepared.target.app_image.alias,
        "app_container_id": update.candidate_app_container_id,
        "verified_state": final_installation.state,
        "volumes_preserved": lifecycle::VOLUMES,
    }))
}

fn complete_candidate_forward(
    d: &Docker,
    r: &Registry,
    root: &Path,
    installation: &Installation,
    journal: &Journal,
    update: &mut UpdateJournal,
    previous_manifest: &Manifest,
    candidate_manifest: &Manifest,
    verify: VerifyRelease<'_>,
    promote: PromoteBaseline<'_>,
) -> Result<Value> {
    ensure!(matches!(update.phase, Phase::CommitIntent | Phase::Committed),
        "Forward recovery requires a durable commit decision");
    write_candidate_files(root, installation, update)?;
    ensure_candidate_alias(
        d,
        &update.candidate_app_alias,
        &update.candidate_app_engine_id,
        candidate_manifest,
    )?;
    let mut observed = observe_placement(
        d,
        installation,
        journal,
        update,
        previous_manifest,
        candidate_manifest,
    )?;
    if observed.placement == Placement::UnknownOrMultiple {
        bail!("Observed project inventory is ambiguous during forward recovery");
    }
    set_gate(root, &update.candidate_version, false)?;
    if observed.placement != Placement::Candidate
        || !observed.app.as_ref().is_some_and(ContainerSnapshot::healthy)
    {
        if let Some(app) = observed.app.as_ref() {
            if app.running {
                stop_app_gracefully(d, &app.id)?;
            }
        }
        d.check_identity()?;
        d.compose(root, &installation.plan.project, APP_COMPOSE_ARGS, 150)
            .context("Candidate forward Compose recovery failed")?;
        d.check_identity()?;
        observed = observe_placement(
            d,
            installation,
            journal,
            update,
            previous_manifest,
            candidate_manifest,
        )?;
        ensure!(
            observed.placement == Placement::Candidate,
            "Candidate application container is not placed during forward recovery"
        );
        ensure!(
            observed.app.as_ref().is_some_and(ContainerSnapshot::healthy),
            "Candidate application container is not healthy during forward recovery"
        );
    }
    let app = observed
        .app
        .as_ref()
        .ok_or_else(|| anyhow!("Candidate application container is missing"))?;
    verify_project_network(d, root, installation, journal, &observed.containers)?;
    let mut candidate_journal = journal.clone();
    candidate_journal.plan_hash = update.candidate_plan_hash.clone();
    candidate_journal
        .owned_resources
        .insert("container:app".into(), app.id.clone());
    write_installation_journal(root, &candidate_journal)?;
    update.candidate_app_container_id = Some(app.id.clone());
    save_journal(root, update)?;
    let candidate_installation = installation_for_candidate(installation, update);
    let verify_out = verify_candidate_bounded(
        d,
        root,
        &candidate_installation,
        &candidate_journal,
        candidate_manifest,
        verify,
    )?;
    let mut final_installation = candidate_installation;
    final_installation.state = verify_out["state"]
        .as_str()
        .unwrap_or("READY")
        .to_string();
    registry::write_json(&root.join("installation.json"), &final_installation)?;
    if update.phase == Phase::CommitIntent {
        save_phase(root, update, Phase::Committed)?;
    }
    promote(d, r, update.instance_id, &update.target_json)
        .context("Committed update baseline promotion failed; startup reconciliation will retry")?;
    remove_journal(root)?;
    Ok(json!({
        "schema_version": 1,
        "state": "COMMITTED",
        "instance": update.instance_id,
        "from_version": update.previous_version,
        "to_version": update.candidate_version,
        "source_commit": update.source_commit,
        "app_alias": update.candidate_app_alias,
        "app_container_id": update.candidate_app_container_id,
        "verified_state": final_installation.state,
    }))
}

fn load_update_journal(root: &Path) -> Result<Option<UpdateJournal>> {
    let path = journal_path(root);
    if fs::symlink_metadata(&path).is_err() {
        return Ok(None);
    }
    registry::read_json(&path)
        .map(Some)
        .context("Update journal is malformed or inaccessible")
}

/// Each managed file is replaced atomically, but the set is not atomic. During
/// restart, accept only the two recorded values for each file. Reconciliation
/// still runs under the daemon and instance locks before the first IPC poll.
pub(crate) fn agent_manifest(root: &Path, installation: &Installation) -> Result<Manifest> {
    let original_error = match lifecycle::manifest(root, installation) {
        Ok(manifest) => return Ok(manifest),
        Err(error) => error,
    };
    let Some(update) = load_update_journal(root)? else {
        return Err(original_error);
    };
    validate_journal_shape(&update, installation.plan.id, &installation.plan.daemon_id)?;
    let expected = if installation.release_version == update.previous_version {
        installation_for_previous(installation, &update)
    } else {
        ensure!(installation.release_version == update.candidate_version);
        installation_for_candidate(installation, &update)
    };
    ensure!(
        installation.plan.project == update.project
            && installation.plan.package_sha256 == expected.plan.package_sha256
            && installation.compose_sha256 == expected.compose_sha256
            && installation.env_sha256 == expected.env_sha256
            && installation.manifest_sha256 == expected.manifest_sha256,
        "Installation does not match the interrupted update"
    );
    let recorded = |file: &str, before: &str, after: &str| -> Result<String> {
        let path = root.join(file);
        registry::no_links(&path)?;
        let digest = verification::hash(&path)?;
        ensure!(digest == before || digest == after, "Unrecognized interrupted update file");
        Ok(digest)
    };
    let mut observed = expected;
    observed.manifest_sha256 = recorded(
        "release-manifest.json",
        &update.previous_manifest_sha256,
        &update.candidate_manifest_sha256,
    )?;
    observed.env_sha256 = recorded(
        verification::ENV_FILE,
        &update.previous_env_sha256,
        &update.candidate_env_sha256,
    )?;
    lifecycle::manifest(root, &observed)
}

fn promote_real(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    target: &Value,
) -> Result<()> {
    crate::release_channel::promote_verified_update_baseline(d, r, id, target)
}

fn reconcile_locked(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    verify: VerifyRelease<'_>,
    promote: PromoteBaseline<'_>,
) -> Result<Value> {
    let root = r.instance(id);
    let Some(mut update) = load_update_journal(&root)? else {
        return Ok(json!({"schema_version": 1, "state": "NO_PENDING_UPDATE"}));
    };
    let installation = r.read(id)?;
    ensure!(
        installation.plan.daemon_id == d.id,
        "Installation belongs to another Docker daemon"
    );
    d.check_identity()?;
    validate_journal_shape(&update, id, &d.id)?;
    ensure!(
        update.project == installation.plan.project,
        "Update journal project differs from the installation"
    );
    ensure!(
        installation.release_version == update.previous_version
            || installation.release_version == update.candidate_version,
        "Installation record version differs from the update journal"
    );
    let journal: Journal = registry::read_json(&root.join("journal.json"))
        .context("Installation journal is malformed")?;
    ensure!(
        journal.schema_version == 1
            && journal.deployment_id == id
            && journal.daemon_id == d.id
            && (journal.plan_hash == update.previous_plan_hash
                || journal.plan_hash == update.candidate_plan_hash),
        "Installation journal identity differs"
    );
    for service in DATA_SERVICES {
        let stored = update
            .previous_data_containers
            .get(service)
            .ok_or_else(|| anyhow!("Update journal is missing data container {service}"))?;
        ensure!(
            journal.owned_resources.get(&format!("container:{service}")) == Some(stored),
            "Recorded data container identity differs from update journal for {service}"
        );
    }
    let previous_manifest = update.previous_manifest()?;
    let candidate_manifest = update.candidate_manifest()?;
    if update.phase == Phase::ManualRecoveryRequired {
        bail!("MANUAL_RECOVERY_REQUIRED: update journal for instance {id} is sticky");
    }
    match update.phase {
        Phase::RolledBack => {
            // Rollback was validated and persisted, but cleanup may have been interrupted.
            let observed = observe_placement(d, &installation, &journal, &update, &previous_manifest, &candidate_manifest)?;
            ensure!(observed.placement == Placement::Previous && installation.release_version == update.previous_version,
                "MANUAL_RECOVERY_REQUIRED: recorded rollback does not match the active app");
            let verified = verify_candidate_bounded(d, &root, &installation, &journal, &previous_manifest, verify)?;
            remove_journal(&root)?;
            Ok(json!({"state":"ROLLED_BACK", "rolled_back":true, "verified_state":verified["state"], "instance":id}))
        }
        Phase::Staged => {
            let observed = observe_placement(
                d,
                &installation,
                &journal,
                &update,
                &previous_manifest,
                &candidate_manifest,
            )
            .map_err(|error| fail_manual(&root, &mut update, format!("Staged inspection failed: {error:#}")))?;
            if observed.placement == Placement::UnknownOrMultiple {
                return Err(fail_manual(
                    &root,
                    &mut update,
                    "Staged update inventory is ambiguous",
                ));
            }
            let manifest_on_disk = fs::read(root.join("release-manifest.json"))
                .ok()
                .map(|bytes| sha256_hex(&bytes));
            let files_previous = manifest_on_disk.as_deref()
                == Some(update.previous_manifest_sha256.as_str());
            if files_previous && observed.placement == Placement::Previous {
                let previous_installation = write_previous_files(&root, &installation, &update)?;
                if let Some(app) = observed.app.as_ref() {
                    if !app.running {
                        d.compose(&root, &installation.plan.project, APP_COMPOSE_ARGS, 150)
                            .context("Staged cancel previous app restart failed")?;
                    }
                } else {
                    d.compose(&root, &installation.plan.project, APP_COMPOSE_ARGS, 150)
                        .context("Staged cancel previous app restart failed")?;
                }
                let restored = observe_placement(
                    d,
                    &installation,
                    &journal,
                    &update,
                    &previous_manifest,
                    &candidate_manifest,
                )?;
                ensure!(restored.placement == Placement::Previous, "Previous app was not restarted");
                let app = restored
                    .app
                    .as_ref()
                    .ok_or_else(|| anyhow!("Previous app container is missing"))?;
                ensure!(app.healthy(), "Previous app container is not healthy after cancel");
                let mut previous_journal = journal.clone();
                previous_journal.plan_hash = update.previous_plan_hash.clone();
                previous_journal
                    .owned_resources
                    .insert("container:app".into(), app.id.clone());
                write_installation_journal(&root, &previous_journal)?;
                verify_candidate_bounded(
                    d,
                    &root,
                    &previous_installation,
                    &previous_journal,
                    &previous_manifest,
                    verify,
                )?;
                remove_journal(&root)?;
                return Ok(json!({
                    "schema_version": 1,
                    "state": "CANCELED",
                    "instance": id,
                    "release_version": update.previous_version,
                }));
            }
            return rollback_transaction(
                d,
                &root,
                &installation,
                &journal,
                &mut update,
                &previous_manifest,
                &candidate_manifest,
                verify,
                "staged transaction had applied files",
            );
        }
        Phase::ReplacementIntent | Phase::CandidateVerified | Phase::RollbackIntent => {
            return rollback_transaction(
                d,
                &root,
                &installation,
                &journal,
                &mut update,
                &previous_manifest,
                &candidate_manifest,
                verify,
                "interrupted before commit",
            );
        }
        Phase::CommitIntent | Phase::Committed => {
            let result = complete_candidate_forward(
                d,
                r,
                &root,
                &installation,
                &journal,
                &mut update,
                &previous_manifest,
                &candidate_manifest,
                verify,
                promote,
            );
            return match result {
                Ok(value) => Ok(value),
                Err(error) => {
                    let message = format!("{error:#}");
                    if update.phase == Phase::Committed
                        && message.contains("baseline promotion failed")
                    {
                        Err(anyhow!("{message}"))
                    } else {
                        Err(fail_manual(
                            &root,
                            &mut update,
                            format!("Forward recovery failed: {message}"),
                        ))
                    }
                }
            };
        }
        Phase::ManualRecoveryRequired => {
            bail!("MANUAL_RECOVERY_REQUIRED: update journal for instance {id} is sticky")
        }
    }
}

/// Apply a verified, staged app-only update to one installation.
pub fn apply(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    target: &Value,
) -> Result<Value> {
    apply_with(d, r, id, target, &verify_release, &promote_real)
}

/// Reconcile one installation's pending update transaction under its locks.
pub fn reconcile_instance(d: &Docker, r: &Registry, id: Uuid) -> Result<Value> {
    reconcile_instance_with(d, r, id, &verify_release, &promote_real)
}

// Test a registry of independent Agents. Runtime recovery is always instance-scoped.
#[cfg(test)]
fn reconcile_startup_with(
    d: &Docker,
    r: &Registry,
    verify: VerifyRelease<'_>,
    promote: PromoteBaseline<'_>,
) -> Result<Value> {
    d.check_identity()?;
    let mut reconciled = Vec::new();
    for installation in r.list()? {
        let id = installation.plan.id;
        let outcome = reconcile_instance_with(d, r, id, verify, promote)
            .with_context(|| format!("Update reconciliation failed for instance {id}"))?;
        if outcome["state"].as_str() != Some("NO_PENDING_UPDATE") {
            reconciled.push(outcome);
        }
    }
    Ok(json!({"schema_version": 1, "reconciled": reconciled}))
}

fn reconcile_instance_with(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    verify: VerifyRelease<'_>,
    promote: PromoteBaseline<'_>,
) -> Result<Value> {
    let _daemon = r.lock("local-daemon")?;
    let _instance = r.lock(&id.to_string())?;
    reconcile_locked(d, r, id, verify, promote)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::configuration::{Plan, Settings};
    use crate::docker::{DockerRunner, Output};
    use crate::journal::Journal;
    use crate::registry::{self, Registry};
    use crate::verification::{self, Image, Manifest};
    use std::collections::BTreeMap;
    use std::ffi::OsString;
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::sync::{Arc, Mutex};
    use std::time::Duration;
    use uuid::Uuid;

    #[test]
    fn apply_checks_exact_local_relay_and_published_loopback_ports() -> Result<()> {
        let site = SiteOverlay {
            bridge: crate::docker::SiteBridge {
                name: "site-lan".into(), id: "a".repeat(64), alias: "acq-north".into(),
                ot_endpoints: Some("line-a:1102".into()),
            },
            local_relay: Some("10.90.1.1".parse()?),
        };
        let mut info = json!({
            "Config": {"Env": ["FACTORIX_OT_ALLOWLIST=line-a:1102", "FACTORIX_INTEGRATION_LOOPBACK_RELAYS=10.90.1.1"]},
            "HostConfig": {"PortBindings": {
                "8080/tcp": [{"HostIp": "127.0.0.1"}], "8443/tcp": [{"HostIp": "127.0.0.1"}]
            }}
        });
        verify_site_environment(&info, Some(&site))?;
        assert!(verify_site_environment(&info, None).is_err());
        for port in ["8080/tcp", "8443/tcp"] {
            let mut changed = info.clone();
            changed["HostConfig"]["PortBindings"][port][0]["HostIp"] = json!("0.0.0.0");
            assert!(verify_site_environment(&changed, Some(&site)).is_err());
        }
        for relays in [
            json!([]),
            json!(["FACTORIX_INTEGRATION_LOOPBACK_RELAYS=10.90.2.1"]),
            json!(["FACTORIX_INTEGRATION_LOOPBACK_RELAYS=10.90.1.1", "FACTORIX_INTEGRATION_LOOPBACK_RELAYS=10.90.1.1"]),
        ] {
            info["Config"]["Env"] = relays;
            info["Config"]["Env"].as_array_mut().unwrap().push(json!("FACTORIX_OT_ALLOWLIST=line-a:1102"));
            assert!(verify_site_environment(&info, Some(&site)).is_err());
        }
        Ok(())
    }

    #[derive(Clone)]
    struct MockContainer {
        id: String,
        service: String,
        image_id: String,
        config_image: String,
        release_version: String,
        running: bool,
        status: String,
        health: String,
        labels: Value,
        mounts: Value,
        ports: Value,
    }

    #[derive(Clone)]
    struct CandidateImage {
        version: String,
        commit: String,
        config_identity: String,
        engine_id: String,
        signed_reference: String,
    }

    struct FakeState {
        daemon_id: String,
        instance_id: String,
        net_name: String,
        net_id: String,
        containers: BTreeMap<String, MockContainer>,
        aliases: BTreeMap<String, String>,
        candidate: CandidateImage,
        calls: Vec<Vec<String>>,
        next_id: u128,
        fail_candidate_compose: bool,
        unhealthy_candidate: bool,
    }

    struct FakeDocker {
        state: Mutex<FakeState>,
    }

    impl FakeDocker {
        fn calls(&self) -> Vec<Vec<String>> {
            self.state.lock().unwrap().calls.clone()
        }
        fn app(&self) -> MockContainer {
            self.state
                .lock()
                .unwrap()
                .containers
                .values()
                .find(|container| container.service == "app")
                .cloned()
                .expect("app container must exist")
        }
        fn container_ids(&self) -> BTreeMap<String, String> {
            self.state
                .lock()
                .unwrap()
                .containers
                .values()
                .map(|container| (container.service.clone(), container.id.clone()))
                .collect()
        }
        fn set_fail_candidate_compose(&self, value: bool) {
            self.state.lock().unwrap().fail_candidate_compose = value;
        }
        fn set_unhealthy_candidate(&self, value: bool) {
            self.state.lock().unwrap().unhealthy_candidate = value;
        }
        fn clear_calls(&self) {
            self.state.lock().unwrap().calls.clear();
        }
    }

    impl DockerRunner for FakeDocker {
        fn invoke(
            &self,
            args: &[OsString],
            input: Option<&[u8]>,
            _timeout: Duration,
        ) -> Result<Output> {
            assert!(input.is_none(), "test Docker shim must not receive stdin");
            let args: Vec<String> = args
                .iter()
                .map(|arg| arg.to_string_lossy().into_owned())
                .collect();
            let mut guard = self.state.lock().unwrap();
            guard.calls.push(args.clone());
            let state = &mut *guard;
            let ok = |stdout: Vec<u8>| -> Result<Output> {
                Ok(Output {
                    success: true,
                    stdout,
                })
            };
            let fail = || -> Result<Output> {
                Ok(Output {
                    success: false,
                    stdout: Vec::new(),
                })
            };
            match args.first().map(String::as_str) {
                Some("info") => ok(format!("{}\n", state.daemon_id).into_bytes()),
                Some("ps") => {
                    let ids: Vec<&str> = state
                        .containers
                        .values()
                        .map(|container| container.id.as_str())
                        .collect();
                    let mut body = ids.join("\n");
                    if !body.is_empty() {
                        body.push('\n');
                    }
                    ok(body.into_bytes())
                }
                Some("container") => {
                    let format = args.get(3).map(String::as_str).unwrap_or("");
                    let id = args.get(4).map(String::as_str).unwrap_or("");
                    let container = state
                        .containers
                        .get(id)
                        .cloned()
                        .ok_or_else(|| anyhow!("unknown fixture container {id}"))?;
                    match format {
                        "{{json .Config.Labels}}" => {
                            ok(serde_json::to_vec(&container.labels)?)
                        }
                        "{{.Image}}" => ok(format!("{}\n", container.image_id).into_bytes()),
                        "{{json .Mounts}}" => ok(serde_json::to_vec(&container.mounts)?),
                        "{{json .HostConfig.PortBindings}}" => {
                            ok(serde_json::to_vec(&container.ports)?)
                        }
                        "{{json .}}" => {
                            let mut networks = serde_json::Map::new();
                            networks.insert(
                                state.net_name.clone(),
                                json!({"NetworkID": state.net_id}),
                            );
                            let info = json!({
                                "Id": container.id,
                                "Image": container.image_id,
                                "Config": {
                                    "Image": container.config_image,
                                    "Labels": container.labels,
                                },
                                "State": {
                                    "Running": container.running,
                                    "Status": container.status,
                                    "ExitCode": 0,
                                    "OOMKilled": false,
                                    "Health": {"Status": container.health},
                                },
                                "Mounts": container.mounts,
                                "HostConfig": {"PortBindings": container.ports},
                                "NetworkSettings": {"Networks": networks},
                            });
                            ok(serde_json::to_vec(&info)?)
                        }
                        other => bail!("unexpected container inspect format {other}"),
                    }
                }
                Some("network") => match args.get(1).map(String::as_str) {
                    Some("ls") => ok(format!("{}\n", state.net_name).into_bytes()),
                    Some("inspect") => {
                        let mut containers = serde_json::Map::new();
                        for id in state.containers.keys() {
                            containers.insert(id.clone(), json!({}));
                        }
                        ok(serde_json::to_vec(&json!({
                            "Id": state.net_id,
                            "Labels": {
                                "com.factorix.managed": "true",
                                "com.factorix.instance-id": state.instance_id,
                            },
                            "Containers": containers,
                        }))?)
                    }
                    _ => fail(),
                },
                Some("image") => match args.get(1).map(String::as_str) {
                    Some("inspect") => {
                        let reference = args.last().map(String::as_str).unwrap_or("");
                        let candidate = &state.candidate;
                        let matches_candidate = reference == candidate.signed_reference
                            || reference == candidate.engine_id
                            || reference == candidate.config_identity
                            || state
                                .aliases
                                .get(reference)
                                .is_some_and(|id| id == &candidate.engine_id);
                        if matches_candidate {
                            ok(serde_json::to_vec(&json!({
                                "Id": candidate.engine_id,
                                "Os": "linux",
                                "Architecture": "amd64",
                                "RepoDigests": [candidate.signed_reference],
                                "Config": {"Labels": {
                                    "com.factorix.product": "FactoriX",
                                    "org.opencontainers.image.version": candidate.version,
                                    "org.opencontainers.image.revision": candidate.commit,
                                }},
                            }))?)
                        } else {
                            fail()
                        }
                    }
                    Some("ls") => {
                        let reference = args
                            .iter()
                            .filter_map(|arg| arg.strip_prefix("reference="))
                            .next()
                            .unwrap_or("");
                        if let Some(id) = state.aliases.get(reference) {
                            ok(format!("{reference} {id}\n").into_bytes())
                        } else {
                            ok(Vec::new())
                        }
                    }
                    Some("tag") => {
                        let source = args.get(2).map(String::as_str).unwrap_or("");
                        let destination = args.get(3).map(String::as_str).unwrap_or("");
                        let id = if source == state.candidate.engine_id
                            || source == state.candidate.config_identity
                        {
                            state.candidate.engine_id.clone()
                        } else if let Some(id) = state.aliases.get(source) {
                            id.clone()
                        } else {
                            return fail();
                        };
                        if let Some(existing) = state.aliases.get(destination) {
                            if existing != &id {
                                return fail();
                            }
                        } else {
                            state.aliases.insert(destination.to_string(), id);
                        }
                        ok(Vec::new())
                    }
                    _ => fail(),
                },
                Some("stop") => {
                    let id = args.last().map(String::as_str).unwrap_or("");
                    let container = state
                        .containers
                        .get_mut(id)
                        .ok_or_else(|| anyhow!("unknown stop target {id}"))?;
                    container.running = false;
                    container.status = "exited".into();
                    ok(Vec::new())
                }
                Some("compose") => {
                    let root = PathBuf::from(
                        args.get(2)
                            .ok_or_else(|| anyhow!("compose call has no project directory"))?,
                    );
                    let manifest: Manifest =
                        registry::read_json(&root.join("release-manifest.json"))?;
                    let app = manifest
                        .images
                        .get("app")
                        .ok_or_else(|| anyhow!("fixture manifest has no app image"))?;
                    if state.fail_candidate_compose
                        && manifest.version == state.candidate.version
                    {
                        return fail();
                    }
                    let old = state
                        .containers
                        .values()
                        .find(|container| container.service == "app")
                        .cloned();
                    if let Some(old) = old.as_ref() {
                        state.containers.remove(&old.id);
                    }
                    state.next_id += 1;
                    let new_id = format!("{:064x}", 0x1000u128 + state.next_id);
                    let unhealthy = state.unhealthy_candidate
                        && manifest.version == state.candidate.version;
                    let mut labels = old
                        .as_ref()
                        .map(|container| container.labels.clone())
                        .unwrap_or_else(|| json!({}));
                    labels["com.docker.compose.service"] = json!("app");
                    labels["com.factorix.managed"] = json!("true");
                    labels["com.factorix.instance-id"] = json!(state.instance_id);
                    labels["com.factorix.release-version"] = json!(manifest.version);
                    let mounts = old
                        .as_ref()
                        .map(|container| container.mounts.clone())
                        .unwrap_or_else(|| json!([]));
                    let ports = old
                        .as_ref()
                        .map(|container| container.ports.clone())
                        .unwrap_or_else(|| json!({}));
                    let container = MockContainer {
                        id: new_id.clone(),
                        service: "app".into(),
                        image_id: app.image_id.clone(),
                        config_image: app.alias.clone(),
                        release_version: manifest.version.clone(),
                        running: true,
                        status: "running".into(),
                        health: if unhealthy { "unhealthy" } else { "healthy" }.into(),
                        labels,
                        mounts,
                        ports,
                    };
                    state.containers.insert(new_id, container);
                    ok(Vec::new())
                }
                _ => Err(anyhow!("unexpected fake Docker invocation: {args:?}")),
            }
        }
    }

    struct Fixture {
        _dir: tempfile::TempDir,
        registry: Registry,
        id: Uuid,
        root: PathBuf,
        plan: Plan,
        docker: Docker,
        fake: Arc<FakeDocker>,
        installation: Installation,
        manifest: Manifest,
        candidate_alias: String,
        candidate_engine_id: String,
        candidate_manifest_digest: String,
    }

    impl Fixture {
        fn new() -> Result<Self> {
            let dir = tempfile::tempdir()?;
            let registry = Registry {
                root: dir.path().join("managed"),
            };
            registry.init()?;
            let id = Uuid::parse_str("11111111-1111-4111-8111-111111111111")?;
            let plan = Plan {
                id,
                project: format!("factorix-{}", id.simple()),
                settings: Settings::default(),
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
            fs::create_dir_all(&root)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(&root, fs::Permissions::from_mode(0o700))?;
            }
            registry::write(&root.join("compose.yaml"), b"name: fixture\n")?;
            let version_a = "1.0.0-beta.1";
            let app_alias_a = "factorix/appliance:1.0.0-beta.1";
            let mut env = BTreeMap::new();
            env.insert("FX_PROJECT_NAME".into(), plan.project.clone());
            env.insert("FX_INSTANCE_ID".into(), plan.id.to_string());
            env.insert("FX_RELEASE_VERSION".into(), version_a.into());
            env.insert("FX_APP_IMAGE".into(), app_alias_a.into());
            env.insert("FX_APP_SECRET_FILES".into(), "1".into());
            for (index, (key, _)) in
                crate::provisioning::RUNTIME_SECRET_FILES.iter().enumerate()
            {
                env.insert((*key).into(), format!("synthetic-secret-{index}"));
            }
            let env_body: String = env.iter().map(|(key, value)| format!("{key}={value}\n")).collect();
            registry::write(&root.join("installation.env"), env_body.as_bytes())?;
            crate::provisioning::write_runtime_secret_files(&root, &env)?;
            fs::create_dir(root.join("update-control"))?;
            registry::write(&root.join("update-control/mode"), b"run\n")?;

            let mut images = BTreeMap::new();
            images.insert(
                "app".into(),
                Image {
                    alias: app_alias_a.into(),
                    image_id: format!("sha256:{}", "a".repeat(64)),
                    manifest_digest: Some(format!("sha256:{}", "9".repeat(64))),
                },
            );
            images.insert(
                "postgres".into(),
                Image {
                    alias: "factorix/postgres:17".into(),
                    image_id: format!("sha256:{}", "b".repeat(64)),
                    manifest_digest: Some(format!("sha256:{}", "8".repeat(64))),
                },
            );
            images.insert(
                "rabbitmq".into(),
                Image {
                    alias: "factorix/rabbitmq:4".into(),
                    image_id: format!("sha256:{}", "c".repeat(64)),
                    manifest_digest: Some(format!("sha256:{}", "7".repeat(64))),
                },
            );
            images.insert(
                "tdengine".into(),
                Image {
                    alias: "factorix/tdengine:3".into(),
                    image_id: format!("sha256:{}", "d".repeat(64)),
                    manifest_digest: Some(format!("sha256:{}", "6".repeat(64))),
                },
            );
            let manifest = Manifest {
                schema_version: 2,
                version: version_a.into(),
                source_commit: "0123456789abcdef0123456789abcdef01234567".into(),
                alembic_head: "0027_rbac_roles".into(),
                images,
                capabilities: Default::default(),
            };
            manifest.validate()?;
            registry::write_json(&root.join("release-manifest.json"), &manifest)?;
            let installation = Installation {
                schema_version: 1,
                plan: plan.clone(),
                release_version: version_a.into(),
                state: "READY".into(),
                compose_sha256: verification::hash(&root.join("compose.yaml"))?,
                env_sha256: verification::hash(&root.join("installation.env"))?,
                manifest_sha256: verification::hash(&root.join("release-manifest.json"))?,
            };
            registry::write_json(&root.join("installation.json"), &installation)?;

            let mut journal = Journal::new(&plan, "install")?;
            journal.operation_id = Uuid::from_u128(42);
            journal.state = "COMPLETE".into();
            let container_ids = [
                ("postgres", "1".repeat(64)),
                ("rabbitmq", "2".repeat(64)),
                ("tdengine", "3".repeat(64)),
                ("app", "4".repeat(64)),
            ];
            let net_name = format!("{}-net", plan.project);
            let net_id = "net-fixture-id".to_string();
            let mut containers = BTreeMap::new();
            for (service, cid) in &container_ids {
                let mounts = match *service {
                    "postgres" => json!([{
                        "Type": "volume",
                        "Name": format!("{}-pg-data", plan.project),
                        "Destination": "/var/lib/postgresql/data",
                        "RW": true,
                    }]),
                    "rabbitmq" => json!([{
                        "Type": "volume",
                        "Name": format!("{}-rmq-data", plan.project),
                        "Destination": "/var/lib/rabbitmq",
                        "RW": true,
                    }]),
                    "tdengine" => json!([
                        {"Type": "volume", "Name": format!("{}-td-data", plan.project), "Destination": "/var/lib/taos", "RW": true},
                        {"Type": "volume", "Name": format!("{}-td-log", plan.project), "Destination": "/var/log/taos", "RW": true},
                    ]),
                    "app" => {
                        let mut items = vec![json!({
                            "Type": "volume",
                            "Name": format!("{}-app-data", plan.project),
                            "Destination": "/data",
                            "RW": true,
                        })];
                        for (_, name) in crate::provisioning::RUNTIME_SECRET_FILES {
                            items.push(json!({
                                "Type": "bind",
                                "Source": root.join("runtime-secrets").join(name).to_string_lossy(),
                                "Destination": format!("/run/secrets/{name}"),
                                "RW": false,
                            }));
                        }
                        Value::Array(items)
                    }
                    _ => unreachable!(),
                };
                let ports = if *service == "app" {
                    json!({
                        "8080/tcp": [{"HostIp": plan.http_bind, "HostPort": plan.http_port.to_string()}],
                        "8443/tcp": [{"HostIp": plan.https_bind, "HostPort": plan.https_port.to_string()}],
                    })
                } else {
                    json!({})
                };
                let labels = json!({
                    "com.factorix.managed": "true",
                    "com.factorix.instance-id": plan.id.to_string(),
                    "com.factorix.provisioning-id": journal.operation_id.to_string(),
                    "com.factorix.release-version": version_a,
                    "com.docker.compose.service": service,
                });
                let image = &manifest.images[*service];
                let container = MockContainer {
                    id: cid.clone(),
                    service: (*service).into(),
                    image_id: image.image_id.clone(),
                    config_image: image.alias.clone(),
                    release_version: version_a.into(),
                    running: true,
                    status: "running".into(),
                    health: "healthy".into(),
                    labels,
                    mounts,
                    ports,
                };
                containers.insert(cid.clone(), container);
                journal
                    .owned_resources
                    .insert(format!("container:{service}"), cid.clone());
            }
            journal.owned_resources.insert(net_name.clone(), net_id.clone());
            journal.save(&root)?;

            let candidate_alias = "factorix/appliance:1.0.0-beta.2".to_string();
            let candidate_engine_id = format!("sha256:{}", "3".repeat(64));
            let candidate_manifest_digest = format!("sha256:{}", "4".repeat(64));
            let candidate = CandidateImage {
                version: "1.0.0-beta.2".into(),
                commit: "fedcba9876543210fedcba9876543210fedcba98".into(),
                config_identity: candidate_engine_id.clone(),
                engine_id: candidate_engine_id.clone(),
                signed_reference: format!("{REPOSITORY_STAGING}@{candidate_manifest_digest}"),
            };
            let mut aliases = BTreeMap::new();
            aliases.insert(
                app_alias_a.to_string(),
                manifest.images["app"].image_id.clone(),
            );
            let fake = Arc::new(FakeDocker {
                state: Mutex::new(FakeState {
                    daemon_id: "fixture-daemon".into(),
                    instance_id: plan.id.to_string(),
                    net_name,
                    net_id,
                    containers,
                    aliases,
                    candidate,
                    calls: Vec::new(),
                    next_id: 0,
                    fail_candidate_compose: false,
                    unhealthy_candidate: false,
                }),
            });
            let docker = Docker::with_mock("fixture-daemon", fake.clone());
            Ok(Self {
                _dir: dir,
                registry,
                id,
                root,
                plan,
                docker,
                fake,
                installation,
                manifest,
                candidate_alias,
                candidate_engine_id,
                candidate_manifest_digest,
            })
        }

        fn target(&self) -> Value {
            let dependency = |name: &str| -> Value {
                let image = &self.manifest.images[name];
                json!({
                    "alias": image.alias,
                    "image_id": image.image_id,
                    "manifest_digest": image.manifest_digest,
                })
            };
            json!({
                "schema_version": 1,
                "plan_id": "b".repeat(64),
                "release_id": "c".repeat(64),
                "channel": "staging",
                "remote_repository": REPOSITORY_STAGING,
                "release_version": "1.0.0-beta.2",
                "source_commit": "fedcba9876543210fedcba9876543210fedcba98",
                "alembic_head": "0027_rbac_roles",
                "version_relation": "newer",
                "release_metadata_sha256": "c".repeat(64),
                "compatibility": {
                    "minimum_agent": env!("CARGO_PKG_VERSION"),
                    "minimum_config_schema": 1,
                },
                "package": {
                    "artifact_sha256": "1".repeat(64),
                    "release_metadata_sha256": "c".repeat(64),
                    "manifest_sha256": "2".repeat(64),
                    "package_fingerprint": "5".repeat(64),
                    "compose_sha256": self.installation.compose_sha256,
                },
                "app_image": {
                    "alias": self.candidate_alias,
                    "reference": self.candidate_alias,
                    "engine_id": self.candidate_engine_id,
                    "config_identity": self.candidate_engine_id,
                    "manifest_digest": self.candidate_manifest_digest,
                    "repository": REPOSITORY_STAGING,
                    "platform": "linux/amd64",
                },
                "dependencies": {
                    "postgres": dependency("postgres"),
                    "rabbitmq": dependency("rabbitmq"),
                    "tdengine": dependency("tdengine"),
                },
                "root_source": "embedded_build",
                "release_notes": Value::Null,
                "update_available": true,
            })
        }

        fn file_snapshot(&self) -> Result<(Vec<u8>, Vec<u8>, Vec<u8>, Vec<u8>)> {
            Ok((
                fs::read(self.root.join("release-manifest.json"))?,
                fs::read(self.root.join("installation.env"))?,
                fs::read(self.root.join("installation.json"))?,
                fs::read(self.root.join("journal.json"))?,
            ))
        }
    }

    fn verify_ok(
        _d: &Docker,
        root: &Path,
        installation: &Installation,
        journal: &Journal,
        manifest: &Manifest,
    ) -> Result<Value> {
        let on_disk = lifecycle::manifest(root, installation)?;
        ensure!(on_disk.version == manifest.version);
        ensure!(installation.release_version == manifest.version);
        ensure!(journal.owned_resources.contains_key("container:app"));
        let state = if gate_held(root, &manifest.version)? { "CANDIDATE_PREFLIGHT" } else { "READY" };
        Ok(json!({
            "state": state,
            "version": manifest.version,
            "source_commit": manifest.source_commit,
            "alembic_head": manifest.alembic_head,
            "observed_alembic_head": manifest.alembic_head,
        }))
    }

    #[test]
    fn cold_start_retries_only_explicit_pending_with_unchanged_identity() -> Result<()> {
        let f = Fixture::new()?;
        let (installed, journal) = crate::installation::current(&f.docker, &f.registry, f.id)?;
        for (mismatch, expected_calls) in [(false, 3), (true, 1)] {
            let calls = std::cell::Cell::new(0);
            let result = verify_candidate_bounded(
                &f.docker, &f.root, &installed, &journal, &f.manifest,
                &|d, root, i, j, m| {
                    calls.set(calls.get() + 1);
                    let mut out = verify_ok(d, root, i, j, m)?;
                    if calls.get() < 3 {
                        out["state"] = json!("VERIFICATION_INCOMPLETE");
                        if mismatch {
                            out["source_commit"] = json!("unexpected");
                        }
                    }
                    Ok(out)
                },
            );
            assert_eq!(result.is_ok(), !mismatch);
            assert_eq!(calls.get(), expected_calls);
        }
        Ok(())
    }

    fn verify_fail_candidate(
        d: &Docker,
        root: &Path,
        installation: &Installation,
        journal: &Journal,
        manifest: &Manifest,
    ) -> Result<Value> {
        if manifest.version == "1.0.0-beta.2" {
            bail!("synthetic candidate verification failure");
        }
        verify_ok(d, root, installation, journal, manifest)
    }

    fn verify_always_fail(
        _d: &Docker,
        _root: &Path,
        _installation: &Installation,
        _journal: &Journal,
        _manifest: &Manifest,
    ) -> Result<Value> {
        bail!("synthetic verification failure")
    }

    fn promote_noop(
        _d: &Docker,
        _r: &Registry,
        _id: Uuid,
        _target: &Value,
    ) -> Result<()> {
        Ok(())
    }

    #[test]
    fn app_only_update_commits_and_preserves_data_containers() -> Result<()> {
        let fixture = Fixture::new()?;
        let before_ids = fixture.fake.container_ids();
        let user_target = fixture.target();
        let result = apply_with(
            &fixture.docker,
            &fixture.registry,
            fixture.id,
            &user_target,
            &verify_ok,
            &promote_noop,
        )?;
        assert_eq!(result["status"], "COMMITTED");
        assert_eq!(result["from_version"], "1.0.0-beta.1");
        assert_eq!(result["to_version"], "1.0.0-beta.2");
        assert!(!fixture.root.join(registry::UPDATE_JOURNAL_FILE).exists());

        let installation = fixture.registry.read(fixture.id)?;
        assert_eq!(installation.release_version, "1.0.0-beta.2");
        assert_eq!(installation.state, "READY");
        let manifest: Manifest =
            registry::read_json(&fixture.root.join("release-manifest.json"))?;
        assert_eq!(manifest.version, "1.0.0-beta.2");
        assert_eq!(manifest.images["app"].alias, fixture.candidate_alias);
        assert_eq!(manifest.images["app"].image_id, fixture.candidate_engine_id);
        assert_eq!(
            manifest.images["app"].manifest_digest.as_deref(),
            Some(fixture.candidate_manifest_digest.as_str())
        );
        assert_eq!(
            installation.manifest_sha256,
            verification::hash(&fixture.root.join("release-manifest.json"))?
        );
        assert_eq!(
            installation.env_sha256,
            verification::hash(&fixture.root.join("installation.env"))?
        );
        let env_text = fs::read_to_string(fixture.root.join("installation.env"))?;
        assert!(env_text.contains("FX_RELEASE_VERSION=1.0.0-beta.2\n"));
        assert!(env_text.contains(&format!("FX_APP_IMAGE={}\n", fixture.candidate_alias)));
        assert!(env_text.contains("FACTORIX_DATABASE_URL=synthetic-secret-0\n"));

        let history: Vec<String> = registry::read_json(
            &fixture.root.join(verification::RELEASE_VERSIONS_FILE),
        )?;
        assert_eq!(history, vec!["1.0.0-beta.1", "1.0.0-beta.2"]);

        let after_ids = fixture.fake.container_ids();
        for service in DATA_SERVICES {
            assert_eq!(after_ids[service], before_ids[service]);
        }
        assert_ne!(after_ids["app"], before_ids["app"]);
        let app = fixture.fake.app();
        assert_eq!(app.release_version, "1.0.0-beta.2");
        assert_eq!(app.config_image, fixture.candidate_alias);
        assert!(app.running && app.health == "healthy");
        let on_disk_journal: Journal = registry::read_json(&fixture.root.join("journal.json"))?;
        assert_eq!(
            on_disk_journal.owned_resources["container:app"],
            after_ids["app"]
        );
        let inventory: Value =
            registry::read_json(&fixture.root.join("resource-inventory.json"))?;
        assert_eq!(inventory["owned"]["container:app"], after_ids["app"]);

        let calls = fixture.fake.calls();
        let stop_calls: Vec<_> = calls
            .iter()
            .filter(|call| call.first().map(String::as_str) == Some("stop"))
            .collect();
        assert_eq!(stop_calls.len(), 1);
        assert_eq!(
            stop_calls[0].last().map(String::as_str),
            Some(before_ids["app"].as_str())
        );
        let compose_calls: Vec<_> = calls
            .iter()
            .filter(|call| call.first().map(String::as_str) == Some("compose"))
            .collect();
        assert_eq!(compose_calls.len(), 1);
        let up = compose_calls[0]
            .iter()
            .position(|arg| arg == "up")
            .expect("compose up");
        assert_eq!(&compose_calls[0][up..], APP_COMPOSE_ARGS);
        assert!(!calls
            .iter()
            .any(|call| matches!(call.first().map(String::as_str), Some("run" | "rm" | "volume"))));
        assert!(calls.iter().any(|call| {
            call.first().map(String::as_str) == Some("image")
                && call.get(1).map(String::as_str) == Some("tag")
                && call.get(2).map(String::as_str) == Some(fixture.candidate_engine_id.as_str())
                && call.get(3).map(String::as_str) == Some(fixture.candidate_alias.as_str())
        }));
        Ok(())
    }

    #[test]
    fn retained_storage_labels_require_history_and_keep_their_container_ids() -> Result<()> {
        let fixture = Fixture::new()?;
        let before = fixture.fake.container_ids();
        let original = "1.0.0-beta.0";
        {
            let mut state = fixture.fake.state.lock().unwrap();
            for container in state.containers.values_mut().filter(|item| item.service != "app") {
                container.release_version = original.into();
                container.labels["com.factorix.release-version"] = json!(original);
            }
        }
        let attempt = || apply_with(
            &fixture.docker, &fixture.registry, fixture.id, &fixture.target(), &verify_ok, &promote_noop,
        );
        // An unknown storage label must fail before any stop, journal or file mutation.
        let files = fixture.file_snapshot()?;
        assert!(attempt().is_err());
        assert_eq!(fixture.file_snapshot()?, files);
        assert!(!fixture.root.join(registry::UPDATE_JOURNAL_FILE).exists());
        assert!(!fixture.fake.calls().iter().any(|call| matches!(
            call.first().map(String::as_str), Some("stop" | "compose")
        )));
        write_history(&fixture.root, &[original.into(), fixture.installation.release_version.clone()])?;
        assert_eq!(attempt()?["status"], "COMMITTED");
        let after = fixture.fake.container_ids();
        for service in DATA_SERVICES {
            assert_eq!(after[service], before[service]);
        }
        let versions = verification::allowed_data_release_versions(&fixture.root, "1.0.0-beta.2")?;
        assert_eq!(versions.len(), 3);
        assert!(versions.contains(original));
        Ok(())
    }

    #[test]
    fn rejects_invalid_or_unstaged_targets_before_mutation() -> Result<()> {
        let cases: Vec<(&str, Box<dyn Fn(&mut Value)>)> = vec![
            ("older relation", Box::new(|target| target["version_relation"] = json!("older"))),
            ("stable channel", Box::new(|target| target["channel"] = json!("stable"))),
            ("config schema", Box::new(|target| target["compatibility"]["minimum_config_schema"] = json!(2))),
            ("agent version", Box::new(|target| target["compatibility"]["minimum_agent"] = json!("9999.0.0"))),
            ("alembic migration", Box::new(|target| target["alembic_head"] = json!("0028_new"))),
            ("dependency change", Box::new(|target| {
                target["dependencies"]["postgres"]["image_id"] = json!(format!("sha256:{}", "f".repeat(64)));
            })),
            ("compose contract", Box::new(|target| {
                target["package"]["compose_sha256"] = json!("f".repeat(64));
            })),
            ("candidate alias conflict", Box::new(|target| {
                target["app_image"]["alias"] = json!("factorix/appliance:1.0.0-beta.1");
                target["app_image"]["reference"] = json!("factorix/appliance:1.0.0-beta.1");
            })),
            ("missing staged image", Box::new(|target| {
                target["app_image"]["manifest_digest"] = json!(format!("sha256:{}", "7".repeat(64)));
            })),
        ];
        for (name, mutate) in cases {
            let fixture = Fixture::new()?;
            let before = fixture.file_snapshot()?;
            let mut target = fixture.target();
            mutate(&mut target);
            let error = apply_with(
                &fixture.docker,
                &fixture.registry,
                fixture.id,
                &target,
                &verify_ok,
                &promote_noop,
            )
            .expect_err("invalid target must be rejected");
            assert!(
                !format!("{error:#}").is_empty(),
                "{name}: empty error"
            );
            assert!(!fixture.root.join(registry::UPDATE_JOURNAL_FILE).exists(), "{name}");
            assert_eq!(fixture.file_snapshot()?, before, "{name}: files changed");
            assert!(
                !fixture.fake.calls().iter().any(|call| {
                    matches!(
                        call.first().map(String::as_str),
                        Some("stop" | "compose" | "run")
                    ) || (call.first().map(String::as_str) == Some("image")
                        && call.get(1).map(String::as_str) == Some("tag"))
                }),
                "{name}: Docker mutation attempted"
            );
        }
        Ok(())
    }

    #[test]
    fn candidate_start_or_verify_failure_rolls_back_to_previous_app_only() -> Result<()> {
        let cases: Vec<(
            &str,
            bool,
            bool,
            fn(&Docker, &Path, &Installation, &Journal, &Manifest) -> Result<Value>,
        )> = vec![
            ("compose-failure", true, false, verify_ok),
            ("unhealthy-candidate", false, true, verify_ok),
            ("verification-failure", false, false, verify_fail_candidate),
        ];
        for (mode, fail_compose, unhealthy, verifier) in cases {
            let fixture = Fixture::new()?;
            fixture.fake.set_fail_candidate_compose(fail_compose);
            fixture.fake.set_unhealthy_candidate(unhealthy);
            let before_ids = fixture.fake.container_ids();
            let target = fixture.target();
            let result = apply_with(
                &fixture.docker,
                &fixture.registry,
                fixture.id,
                &target,
                &verifier,
                &promote_noop,
            )
            .unwrap_or_else(|error| panic!("{mode}: rollback must return structured success: {error:#}"));
            assert_eq!(result["status"], "ROLLED_BACK", "{mode}");
            assert_eq!(result["rolled_back"], true, "{mode}");
            assert_eq!(result["from_version"], "1.0.0-beta.1", "{mode}");
            assert_eq!(result["to_version"], "1.0.0-beta.2", "{mode}");
            assert_eq!(result["restored_version"], "1.0.0-beta.1", "{mode}");
            assert!(
                result["reason"].as_str().is_some_and(|reason| !reason.is_empty()),
                "{mode}: rollback reason missing"
            );
            assert!(
                !fixture.root.join(registry::UPDATE_JOURNAL_FILE).exists(),
                "{mode}: journal not cleaned up"
            );
            let installation = fixture.registry.read(fixture.id)?;
            assert_eq!(installation.release_version, "1.0.0-beta.1", "{mode}");
            assert_eq!(installation.state, "READY", "{mode}");
            let manifest: Manifest =
                registry::read_json(&fixture.root.join("release-manifest.json"))?;
            assert_eq!(manifest.version, "1.0.0-beta.1", "{mode}");
            assert_eq!(
                manifest.images["app"].alias,
                "factorix/appliance:1.0.0-beta.1",
                "{mode}"
            );
            assert_eq!(
                installation.manifest_sha256,
                verification::hash(&fixture.root.join("release-manifest.json"))?,
                "{mode}"
            );
            assert_eq!(
                installation.env_sha256,
                verification::hash(&fixture.root.join("installation.env"))?,
                "{mode}"
            );
            let env_text = fs::read_to_string(fixture.root.join("installation.env"))?;
            assert!(env_text.contains("FX_RELEASE_VERSION=1.0.0-beta.1\n"), "{mode}");
            assert!(env_text.contains("FX_APP_IMAGE=factorix/appliance:1.0.0-beta.1\n"), "{mode}");
            assert!(
                !fixture.root.join(verification::RELEASE_VERSIONS_FILE).exists(),
                "{mode}: history should be restored to absent"
            );
            let after_ids = fixture.fake.container_ids();
            for service in DATA_SERVICES {
                assert_eq!(after_ids[service], before_ids[service], "{mode}: {service}");
            }
            let app = fixture.fake.app();
            assert_eq!(app.release_version, "1.0.0-beta.1", "{mode}");
            assert_eq!(app.config_image, "factorix/appliance:1.0.0-beta.1", "{mode}");
            assert!(app.running && app.health == "healthy", "{mode}");
            let calls = fixture.fake.calls();
            let compose_calls: Vec<_> = calls
                .iter()
                .filter(|call| call.first().map(String::as_str) == Some("compose"))
                .collect();
            assert_eq!(compose_calls.len(), 2, "{mode}: select candidate and restore calls");
            for call in compose_calls {
                let up = call.iter().position(|arg| arg == "up").expect("compose up");
                assert_eq!(&call[up..], APP_COMPOSE_ARGS, "{mode}");
            }
            assert!(
                !calls.iter().any(|call| {
                    matches!(call.first().map(String::as_str), Some("run" | "rm" | "volume"))
                }),
                "{mode}: migration or removal command observed"
            );
            let stop_calls: Vec<_> = calls
                .iter()
                .filter(|call| call.first().map(String::as_str) == Some("stop"))
                .collect();
            assert!(
                stop_calls.iter().all(|call| {
                    call.last()
                        .map(|id| id == &before_ids["app"] || id != &before_ids["postgres"])
                        .unwrap_or(false)
                }),
                "{mode}: unexpected stop target"
            );
            assert!(stop_calls.len() <= 2, "{mode}");
        }
        Ok(())
    }

    #[test]
    fn ambiguous_rollback_fails_closed_manual_and_stays_sticky() -> Result<()> {
        let fixture = Fixture::new()?;
        fixture.fake.set_unhealthy_candidate(true);
        let target = fixture.target();
        let error = apply_with(
            &fixture.docker,
            &fixture.registry,
            fixture.id,
            &target,
            &verify_always_fail,
            &promote_noop,
        )
        .expect_err("rollback failure must require manual recovery");
        let message = format!("{error:#}");
        assert!(message.contains("MANUAL_RECOVERY_REQUIRED"), "{message}");
        let journal_path = fixture.root.join(registry::UPDATE_JOURNAL_FILE);
        assert!(journal_path.exists());
        let pending: UpdateJournal = registry::read_json(&journal_path)?;
        assert_eq!(pending.phase, Phase::ManualRecoveryRequired);
        let calls_before = fixture.fake.calls().len();
        let error = reconcile_startup_with(&fixture.docker, &fixture.registry, &verify_ok, &promote_noop)
            .expect_err("manual recovery journal must stay sticky");
        assert!(format!("{error:#}").contains("MANUAL_RECOVERY_REQUIRED"));
        assert_eq!(
            registry::read_json::<UpdateJournal>(&journal_path)?.phase,
            Phase::ManualRecoveryRequired
        );
        let mut calls = fixture.fake.calls();
        let new_calls = calls.split_off(calls_before);
        assert!(
            !new_calls.iter().any(|call| {
                matches!(call.first().map(String::as_str), Some("stop" | "compose" | "run"))
            }),
            "sticky manual reconciliation mutated Docker: {new_calls:?}"
        );
        Ok(())
    }

    fn construct_replacement_journal(fixture: &Fixture) -> Result<UpdateJournal> {
        let (installation, journal) =
            crate::installation::current(&fixture.docker, &fixture.registry, fixture.id)?;
        let target = fixture.target();
        let prepared = prepare_apply(
            &fixture.docker,
            &fixture.registry,
            fixture.id,
            &fixture.root,
            &installation,
            &journal,
            &target,
        )?;
        let mut update = create_journal(&installation, &journal, &target, &prepared)?;
        save_new_journal(&fixture.root, &mut update)?;
        ensure_candidate_alias(
            &fixture.docker,
            &prepared.target.app_image.alias,
            &prepared.target.app_image.engine_id,
            &prepared.candidate_manifest,
        )?;
        set_gate(&fixture.root, &update.candidate_version, true)?;
        write_candidate_files(&fixture.root, &installation, &update)?;
        update.phase = Phase::ReplacementIntent;
        save_journal(&fixture.root, &mut update)?;
        fixture
            .docker
            .compose(&fixture.root, &fixture.plan.project, APP_COMPOSE_ARGS, 150)?;
        Ok(update)
    }

    #[test]
    fn agent_accepts_only_known_files_after_interrupted_manifest_replacement() -> Result<()> {
        let fixture = Fixture::new()?;
        let root = &fixture.root;
        let previous = fixture.registry.read(fixture.id)?;
        let previous_env = fs::read(root.join(verification::ENV_FILE))?;
        let update = construct_replacement_journal(&fixture)?;
        registry::write_json(&root.join("installation.json"), &previous)?;
        registry::write(&root.join(verification::ENV_FILE), &previous_env)?;
        assert!(lifecycle::manifest(root, &previous).is_err());
        assert_eq!(agent_manifest(root, &previous)?.version, update.candidate_version);
        let mut unrelated = previous.clone();
        unrelated.plan.id = Uuid::new_v4();
        assert!(agent_manifest(root, &unrelated).is_err());
        registry::write(&root.join(verification::ENV_FILE), b"unknown")?;
        assert!(agent_manifest(root, &previous).is_err());
        registry::write(&root.join(verification::ENV_FILE), &previous_env)?;
        remove_journal(root)?;
        assert!(agent_manifest(root, &previous).is_err());
        Ok(())
    }

    #[test]
    fn lost_candidate_fence_requires_manual_recovery_before_rollback() -> Result<()> {
        for mode in [b"run\n".as_slice(), b"hold:wrong\n", b""] {
            let fixture = Fixture::new()?;
            construct_replacement_journal(&fixture)?;
            let control = fixture.root.join("update-control/mode");
            if mode.is_empty() {
                fs::remove_file(control)?;
            } else {
                registry::write(&control, mode)?;
            }
            fixture.fake.clear_calls();
            let result = reconcile_instance_with(
                &fixture.docker, &fixture.registry, fixture.id, &verify_ok, &promote_noop,
            );
            assert!(result.is_err());
            let saved = load_update_journal(&fixture.root)?.unwrap();
            assert_eq!(saved.phase, Phase::ManualRecoveryRequired);
            assert!(!fixture.fake.calls().iter().any(|args| matches!(
                args.first().map(String::as_str), Some("stop" | "compose" | "run")
            )));
        }
        Ok(())
    }

    #[test]
    fn reconcile_startup_rolls_back_precommit_and_completes_committed_forward() -> Result<()> {
        let clean = Fixture::new()?;
        let outcome = reconcile_startup_with(&clean.docker, &clean.registry, &verify_ok, &promote_noop)?;
        assert_eq!(outcome["reconciled"].as_array().unwrap().len(), 0);

        // Pre-commit crash with candidate files and container placed: roll back app-only.
        let fixture = Fixture::new()?;
        let before_ids = fixture.fake.container_ids();
        let pending = construct_replacement_journal(&fixture)?;
        assert_eq!(pending.phase, Phase::ReplacementIntent);
        let outcome = reconcile_startup_with(&fixture.docker, &fixture.registry, &verify_ok, &promote_noop)?;
        assert_eq!(outcome["reconciled"][0]["state"], "ROLLED_BACK");
        assert!(!fixture.root.join(registry::UPDATE_JOURNAL_FILE).exists());
        let installation = fixture.registry.read(fixture.id)?;
        assert_eq!(installation.release_version, "1.0.0-beta.1");
        let manifest: Manifest =
            registry::read_json(&fixture.root.join("release-manifest.json"))?;
        assert_eq!(manifest.version, "1.0.0-beta.1");
        assert_eq!(
            installation.manifest_sha256,
            verification::hash(&fixture.root.join("release-manifest.json"))?
        );
        assert_eq!(fixture.fake.app().release_version, "1.0.0-beta.1");
        for service in DATA_SERVICES {
            assert_eq!(fixture.fake.container_ids()[service], before_ids[service]);
        }

        // CommitIntent crash: forward-complete without rollback.
        let forward = Fixture::new()?;
        let before_ids = forward.fake.container_ids();
        let mut pending = construct_replacement_journal(&forward)?;
        let candidate_app = forward.fake.app().id;
        pending.candidate_app_container_id = Some(candidate_app);
        pending.phase = Phase::CommitIntent;
        save_journal(&forward.root, &mut pending)?;
        let outcome = reconcile_startup_with(&forward.docker, &forward.registry, &verify_ok, &promote_noop)?;
        assert_eq!(outcome["reconciled"][0]["state"], "COMMITTED");
        assert!(!forward.root.join(registry::UPDATE_JOURNAL_FILE).exists());
        let installation = forward.registry.read(forward.id)?;
        assert_eq!(installation.release_version, "1.0.0-beta.2");
        assert_eq!(installation.state, "READY");
        let manifest: Manifest =
            registry::read_json(&forward.root.join("release-manifest.json"))?;
        assert_eq!(manifest.version, "1.0.0-beta.2");
        assert_eq!(
            installation.manifest_sha256,
            verification::hash(&forward.root.join("release-manifest.json"))?
        );
        for service in DATA_SERVICES {
            assert_eq!(forward.fake.container_ids()[service], before_ids[service]);
        }
        Ok(())
    }
}
