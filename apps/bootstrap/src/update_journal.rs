#![cfg(unix)]
//! Test-only Linux filesystem journal for a future app-only OTA executor.
//!
//! The journal is a single fixed slot bound to an expected transaction context.
//! It records intent before returning effects, but this module performs no
//! container, database, barrier, Agent or authorization action and is not
//! compiled into the product binary.

use crate::{registry, update_transaction::{decide, Action, Decision, Observation, Phase}};
use anyhow::{anyhow, bail, ensure, Context, Result};
use fs2::FileExt;
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File, OpenOptions},
    io::Write,
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
};
use uuid::Uuid;

const JOURNAL_FILE: &str = "ota-journal.json";
const LOCK_FILE: &str = ".ota-journal.lock";
const MAX_JOURNAL_BYTES: u64 = 8 * 1024;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    pub operation_id: Uuid,
    pub instance_id: Uuid,
    pub daemon_id: String,
    pub plan_sha256: String,
    pub previous_image_id: String,
    pub candidate_image_id: String,
}

fn is_lower_hex64(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn is_image_id(value: &str) -> bool {
    value
        .strip_prefix("sha256:")
        .is_some_and(is_lower_hex64)
}

fn validate_binding(binding: &Binding) -> Result<()> {
    ensure!(
        !binding.operation_id.is_nil() && !binding.instance_id.is_nil(),
        "OTA journal binding UUID must not be nil"
    );
    ensure!(
        !binding.daemon_id.is_empty()
            && binding.daemon_id.len() <= 128
            && !binding.daemon_id.bytes().any(|byte| byte < 0x20 || byte == 0x7f),
        "OTA journal binding has an invalid daemon identity"
    );
    ensure!(
        is_lower_hex64(&binding.plan_sha256),
        "OTA journal binding has an invalid plan digest"
    );
    ensure!(
        is_image_id(&binding.previous_image_id) && is_image_id(&binding.candidate_image_id),
        "OTA journal binding has an invalid image identity"
    );
    ensure!(
        binding.previous_image_id != binding.candidate_image_id,
        "OTA journal binding must distinguish previous and candidate images"
    );
    Ok(())
}

fn validate_private_dir(directory: &Path) -> Result<()> {
    ensure!(directory.is_absolute(), "OTA journal directory must be absolute");
    registry::no_links(directory)?;
    let metadata = fs::symlink_metadata(directory)?;
    ensure!(
        metadata.file_type().is_dir(),
        "OTA journal directory must be a real directory"
    );
    ensure!(
        metadata.permissions().mode() & 0o777 == 0o700,
        "OTA journal directory must be owner-only (0700)"
    );
    Ok(())
}

fn validate_private_file(path: &Path, expected_uid: u32, label: &str) -> Result<fs::Metadata> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        !metadata.file_type().is_symlink() && metadata.is_file(),
        "{label} must be a regular file, not a symlink"
    );
    ensure!(
        metadata.permissions().mode() & 0o777 == 0o600,
        "{label} must be owner-only (0600)"
    );
    ensure!(
        metadata.nlink() == 1,
        "{label} must not have additional hard links"
    );
    ensure!(
        metadata.uid() == expected_uid,
        "{label} is not owned by the private journal directory owner"
    );
    Ok(metadata)
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Journal {
    pub schema_version: u32,
    pub binding: Binding,
    pub phase: Phase,
    pub sequence: u64,
}

impl Journal {
    fn new(binding: Binding) -> Self {
        Self {
            schema_version: 1,
            binding,
            phase: Phase::Staged,
            sequence: 1,
        }
    }
}

#[derive(Debug)]
pub struct JournalLease {
    directory: PathBuf,
    binding: Binding,
    directory_uid: u32,
    _lock: File,
}

impl JournalLease {
    /// Acquire the exclusive single-slot lock and validate the expected binding.
    ///
    /// The expected binding is supplied by a future trusted caller; values read
    /// from the journal file are never treated as authorization on their own.
    pub fn open(directory: &Path, expected: &Binding) -> Result<Self> {
        validate_binding(expected)?;
        validate_private_dir(directory)?;
        let directory_uid = fs::symlink_metadata(directory)?.uid();
        let lock_path = directory.join(LOCK_FILE);
        if fs::symlink_metadata(&lock_path).is_ok() {
            validate_private_file(&lock_path, directory_uid, "OTA journal lock")?;
        }
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(0)
            .open(&lock_path)
            .context("Could not open OTA journal lock")?;
        let opened = lock.metadata()?;
        let path_meta = fs::symlink_metadata(&lock_path)?;
        ensure!(
            !path_meta.file_type().is_symlink()
                && path_meta.is_file()
                && opened.dev() == path_meta.dev()
                && opened.ino() == path_meta.ino(),
            "OTA journal lock changed while opening"
        );
        ensure!(
            opened.permissions().mode() & 0o777 == 0o600,
            "OTA journal lock must be owner-only (0600)"
        );
        ensure!(
            opened.nlink() == 1 && opened.uid() == directory_uid,
            "OTA journal lock ownership is not trusted"
        );
        FileExt::try_lock_exclusive(&lock)
            .context("Another OTA transaction is active for this journal")?;
        Ok(Self {
            directory: directory.to_path_buf(),
            binding: expected.clone(),
            directory_uid,
            _lock: lock,
        })
    }

    fn journal_path(&self) -> PathBuf {
        self.directory.join(JOURNAL_FILE)
    }

    fn read_record(&self) -> Result<Journal> {
        let path = self.journal_path();
        registry::no_links(&path)?;
        let metadata = validate_private_file(&path, self.directory_uid, "OTA journal")?;
        ensure!(
            metadata.len() > 0 && metadata.len() <= MAX_JOURNAL_BYTES,
            "OTA journal is empty or exceeds its size bound"
        );
        let data = fs::read(&path).context("Could not read OTA journal")?;
        ensure!(
            data.len() as u64 == metadata.len(),
            "OTA journal changed while reading"
        );
        let record: Journal = serde_json::from_slice(&data).context("OTA journal is malformed")?;
        ensure!(
            record.schema_version == 1,
            "Unsupported OTA journal schema version"
        );
        ensure!(
            record.sequence >= 1,
            "OTA journal sequence must be positive"
        );
        validate_binding(&record.binding)?;
        ensure!(
            record.binding == self.binding,
            "OTA journal binding does not match the expected transaction"
        );
        Ok(record)
    }

    fn sync_directory(&self) -> Result<()> {
        File::open(&self.directory)
            .context("Could not open OTA journal directory")?
            .sync_all()
            .context("Could not sync OTA journal directory")
    }

    /// Create the fixed single slot in `Staged`; an existing slot is never overwritten.
    pub fn create_staged(&self) -> Result<Journal> {
        let path = self.journal_path();
        if fs::symlink_metadata(&path).is_ok() {
            bail!("OTA journal already exists; refusing to overwrite");
        }
        let record = Journal::new(self.binding.clone());
        let bytes = serde_json::to_vec_pretty(&record)?;
        ensure!(
            bytes.len() as u64 <= MAX_JOURNAL_BYTES,
            "OTA journal exceeds its size bound"
        );
        let mut temp = tempfile::NamedTempFile::new_in(&self.directory)
            .context("Could not create OTA journal temporary file")?;
        temp.as_file()
            .set_permissions(fs::Permissions::from_mode(0o600))?;
        temp.as_file_mut().write_all(&bytes)?;
        temp.as_file().sync_all()?;
        temp.persist_noclobber(&path)
            .map_err(|error| anyhow!("OTA journal already exists; refusing to overwrite: {}", error.error))?;
        self.sync_directory()?;
        Ok(record)
    }

    pub fn load(&self) -> Result<Journal> {
        self.read_record()
    }

    /// Reload under the lock, compute the fail-closed decision, and durably persist
    /// any phase change before returning it. A persistence error returns no action:
    /// a later invocation reloads the record because rename may have completed
    /// even when the final directory sync failed.
    pub fn reconcile(&self, observed: Observation) -> Result<(Decision, Journal)> {
        let mut record = self.read_record()?;
        let decision = decide(record.phase, observed);
        if decision.next_phase != record.phase {
            ensure!(
                matches!(decision.action, Action::RecordOnly | Action::RequireManualRecovery),
                "Transaction model requested an effect without a persisted phase transition"
            );
            record.sequence = record
                .sequence
                .checked_add(1)
                .context("OTA journal sequence overflow")?;
            record.phase = decision.next_phase;
            registry::write_json(&self.journal_path(), &record)
                .context("Could not persist OTA journal phase; reload before any action")?;
        }
        Ok((decision, record))
    }

    /// Record the executor-bound fact that the forward commit is durable.
    /// This helper does not commit runtime state, databases or write admission.
    pub fn ack_forward_commit(&self) -> Result<Journal> {
        let mut record = self.read_record()?;
        match record.phase {
            Phase::CommitIntent => {
                record.sequence = record
                    .sequence
                    .checked_add(1)
                    .context("OTA journal sequence overflow")?;
                record.phase = Phase::Committed;
                registry::write_json(&self.journal_path(), &record)
                    .context("Could not persist committed OTA journal phase")?;
                Ok(record)
            }
            Phase::Committed => Ok(record),
            _ => bail!("Forward commit acknowledgement requires a persisted CommitIntent"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::update_transaction::{CandidateHealth, Placement, Writers};
    use std::os::unix::fs::symlink;

    fn private_dir() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700)).unwrap();
        dir
    }

    fn binding(candidate: char) -> Binding {
        Binding {
            operation_id: Uuid::from_u128(10),
            instance_id: Uuid::from_u128(11),
            daemon_id: "fixture-daemon".into(),
            plan_sha256: "a".repeat(64),
            previous_image_id: format!("sha256:{}", "b".repeat(64)),
            candidate_image_id: format!("sha256:{}", candidate.to_string().repeat(64)),
        }
    }

    fn observ(placement: Placement, health: CandidateHealth, writers: Writers) -> Observation {
        Observation {
            identity_matches: true,
            placement,
            candidate_health: health,
            writers,
            prior_image_available: true,
        }
    }

    fn force_file(path: &Path, bytes: &[u8]) {
        fs::write(path, bytes).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }

    #[test]
    fn create_is_no_clobber_and_reads_reject_foreign_malformed_or_oversized_files() {
        let dir = private_dir();
        let expected = binding('c');
        let first = JournalLease::open(dir.path(), &expected).unwrap();
        let record = first.create_staged().unwrap();
        assert_eq!(record.phase, Phase::Staged);
        assert_eq!(record.sequence, 1);
        let path = dir.path().join(JOURNAL_FILE);
        let original = fs::read(&path).unwrap();
        assert!(format!("{:#}", first.create_staged().unwrap_err()).contains("already exists"));
        assert_eq!(fs::read(&path).unwrap(), original);
        drop(first);

        let foreign_lease = JournalLease::open(dir.path(), &binding('d')).unwrap();
        assert!(format!("{:#}", foreign_lease.load().unwrap_err()).contains("does not match"));
        drop(foreign_lease);

        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        assert_eq!(lease.load().unwrap(), record);
        force_file(&path, b"{bad");
        assert!(format!("{:#}", lease.load().unwrap_err()).contains("malformed"));
        let mut too_large = original.clone();
        too_large.resize((MAX_JOURNAL_BYTES + 1) as usize, b' ');
        force_file(&path, &too_large);
        assert!(format!("{:#}", lease.load().unwrap_err()).contains("exceeds"));
        let mut wrong_schema: serde_json::Value = serde_json::from_slice(&original).unwrap();
        wrong_schema["schema_version"] = serde_json::json!(2);
        force_file(&path, &serde_json::to_vec(&wrong_schema).unwrap());
        assert!(format!("{:#}", lease.load().unwrap_err()).contains("Unsupported"));
        let mut wrong_binding: serde_json::Value = serde_json::from_slice(&original).unwrap();
        wrong_binding["binding"]["candidate_image_id"] = serde_json::json!(format!("sha256:{}", "e".repeat(64)));
        force_file(&path, &serde_json::to_vec(&wrong_binding).unwrap());
        assert!(format!("{:#}", lease.load().unwrap_err()).contains("does not match"));
    }

    #[test]
    fn exclusive_lock_overlap_and_private_path_guards_fail_closed() {
        let dir = private_dir();
        let expected = binding('c');
        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        lease.create_staged().unwrap();
        let overlap = JournalLease::open(dir.path(), &expected)
            .err()
            .expect("second lease must be rejected");
        assert!(format!("{overlap:#}").contains("Another OTA transaction is active"));
        drop(lease);
        let reopened = JournalLease::open(dir.path(), &expected).unwrap();
        assert_eq!(reopened.load().unwrap().phase, Phase::Staged);
        drop(reopened);

        let insecure = tempfile::tempdir().unwrap();
        fs::set_permissions(insecure.path(), fs::Permissions::from_mode(0o755)).unwrap();
        assert!(format!("{:#}", JournalLease::open(insecure.path(), &expected).unwrap_err()).contains("0700"));
        assert!(!insecure.path().join(JOURNAL_FILE).exists());

        let linked_dir = private_dir();
        let sentinel = tempfile::NamedTempFile::new().unwrap();
        let bytes = b"sentinel";
        fs::write(sentinel.path(), bytes).unwrap();
        symlink(sentinel.path(), linked_dir.path().join(JOURNAL_FILE)).unwrap();
        let lease = JournalLease::open(linked_dir.path(), &expected).unwrap();
        assert!(format!("{:#}", lease.load().unwrap_err()).contains("symbolic link"));
        assert!(format!("{:#}", lease.create_staged().unwrap_err()).contains("already exists"));
        assert_eq!(fs::read(sentinel.path()).unwrap(), bytes);
        drop(lease);

        let lock_linked = private_dir();
        symlink(sentinel.path(), lock_linked.path().join(LOCK_FILE)).unwrap();
        let error = JournalLease::open(lock_linked.path(), &expected).err().expect("lock symlink must fail");
        assert!(format!("{error:#}").contains("symlink"));
        assert!(!lock_linked.path().join(JOURNAL_FILE).exists());
        assert_eq!(fs::read(sentinel.path()).unwrap(), bytes);
    }

    #[test]
    fn reconcile_persists_transition_before_returning_effects_and_ack_is_gated() {
        let dir = private_dir();
        let expected = binding('c');
        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        lease.create_staged().unwrap();
        let before_ack = lease.load().unwrap();
        assert!(format!("{:#}", lease.ack_forward_commit().unwrap_err()).contains("CommitIntent"));
        assert_eq!(lease.load().unwrap(), before_ack);

        let (decision, saved) = lease.reconcile(observ(Placement::Previous, CandidateHealth::Unknown, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RecordOnly);
        assert_eq!(saved.phase, Phase::ReplacementIntent);
        assert_eq!(saved.sequence, 2);
        drop(lease);

        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        assert_eq!(lease.load().unwrap().phase, Phase::ReplacementIntent);
        let (decision, saved) = lease.reconcile(observ(Placement::Previous, CandidateHealth::Unknown, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::ReplaceOnlyApp);
        assert_eq!(saved.sequence, 2);
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RecordOnly);
        assert_eq!(saved.phase, Phase::CandidateVerified);
        assert_eq!(saved.sequence, 3);
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RecordOnly);
        assert_eq!(saved.phase, Phase::CommitIntent);
        assert_eq!(saved.sequence, 4);
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::MayWriteOrUnknown)).unwrap();
        assert_eq!(decision, crate::update_transaction::Decision { next_phase: Phase::CommitIntent, action: Action::FinishCommitForward });
        assert_eq!(saved.sequence, 4);
        let committed = lease.ack_forward_commit().unwrap();
        assert_eq!(committed.phase, Phase::Committed);
        assert_eq!(committed.sequence, 5);
        assert_eq!(lease.ack_forward_commit().unwrap(), committed);
        drop(lease);

        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        assert_eq!(lease.load().unwrap(), committed);
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::MayWriteOrUnknown)).unwrap();
        assert_eq!(decision.action, Action::Done);
        assert_eq!(saved, committed);
    }

    #[test]
    fn rollback_intent_is_recorded_before_app_only_restore_and_manual_is_sticky() {
        let dir = private_dir();
        let expected = binding('c');
        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        lease.create_staged().unwrap();
        lease.reconcile(observ(Placement::Previous, CandidateHealth::Unknown, Writers::Fenced)).unwrap();
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Failed, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RecordOnly);
        assert_eq!(saved.phase, Phase::RollbackIntent);
        assert_eq!(saved.sequence, 3);
        drop(lease);

        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Failed, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RestorePreviousAppOnly);
        assert_eq!(saved.phase, Phase::RollbackIntent);
        assert_eq!(saved.sequence, 3);
        let (decision, saved) = lease.reconcile(observ(Placement::Previous, CandidateHealth::Unknown, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RecordOnly);
        assert_eq!(saved.phase, Phase::RolledBack);
        assert_eq!(saved.sequence, 4);
        let (decision, _) = lease.reconcile(observ(Placement::Previous, CandidateHealth::Unknown, Writers::MayWriteOrUnknown)).unwrap();
        assert_eq!(decision.action, Action::Done);
        assert!(format!("{:#}", lease.ack_forward_commit().unwrap_err()).contains("CommitIntent"));
        drop(lease);

        let manual_dir = private_dir();
        let lease = JournalLease::open(manual_dir.path(), &expected).unwrap();
        lease.create_staged().unwrap();
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Unknown, Writers::MayWriteOrUnknown)).unwrap();
        assert_eq!(decision.action, Action::RequireManualRecovery);
        assert_eq!(saved.phase, Phase::ManualRecoveryRequired);
        drop(lease);
        let lease = JournalLease::open(manual_dir.path(), &expected).unwrap();
        let (decision, saved2) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RequireManualRecovery);
        assert_eq!(saved2, saved);
        assert!(format!("{:#}", lease.ack_forward_commit().unwrap_err()).contains("CommitIntent"));
    }

    #[test]
    fn commit_intent_fault_never_rolls_back_and_manual_persists_without_action() {
        let dir = private_dir();
        let expected = binding('c');
        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        lease.create_staged().unwrap();
        lease.reconcile(observ(Placement::Previous, CandidateHealth::Unknown, Writers::Fenced)).unwrap();
        lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::Fenced)).unwrap();
        lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::Fenced)).unwrap();
        assert_eq!(lease.load().unwrap().phase, Phase::CommitIntent);
        let (decision, saved) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Failed, Writers::MayWriteOrUnknown)).unwrap();
        assert_eq!(decision.action, Action::RequireManualRecovery);
        assert_eq!(saved.phase, Phase::ManualRecoveryRequired);
        assert_ne!(decision.action, Action::RestorePreviousAppOnly);
        assert_eq!(saved.sequence, 5);
        drop(lease);
        let lease = JournalLease::open(dir.path(), &expected).unwrap();
        let (decision, again) = lease.reconcile(observ(Placement::Candidate, CandidateHealth::Healthy, Writers::Fenced)).unwrap();
        assert_eq!(decision.action, Action::RequireManualRecovery);
        assert_eq!(again, saved);
    }
}
