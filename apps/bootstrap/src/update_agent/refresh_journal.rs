//! A single instance-local Agent swap. App OTA keeps its own independent journal.
//! An interrupted swap always restores the recorded previous executable unless a
//! successful local signed poll has already been durably committed.
use super::{binary, ENABLED};
use crate::{registry, verification};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, path::Path, thread, time::{Duration, Instant}};
use uuid::Uuid;

const JOURNAL: &str = "agent-maintenance.json";
const PREVIOUS: &str = "update-agent.previous";
const READY: &str = "update-agent-ready.json";
const REGISTRATION: &str = "update-registration.json";
const MAX_AGENT: u64 = 64 * 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Prepared, Stopping, Stopped, Authorized, Installed, Starting,
    Restoring, Restored, Committed,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Refresh {
    version: u32,
    instance: Uuid,
    attempt: Uuid,
    previous: String,
    candidate: String,
    phase: Phase,
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn exists(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => {
            registry::no_links(path)?;
            ensure!(path.is_file(), "Unexpected Agent file type");
            Ok(true)
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e.into()),
    }
}

fn read_binary(path: &Path) -> Result<Vec<u8>> {
    ensure!(exists(path)? && (1..=MAX_AGENT).contains(&fs::metadata(path)?.len()), "Invalid Agent binary");
    Ok(fs::read(path)?)
}

fn install(path: &Path, bytes: &[u8], expected: &str) -> Result<()> {
    ensure!(digest(bytes) == expected, "Unexpected executable content");
    registry::write(path, bytes)?;
    checkpoint("binary");
    #[cfg(unix)] {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
        fs::File::open(path)?.sync_all()?;
    }
    checkpoint("permissions");
    ensure!(verification::hash(path)? == expected, "Agent copy failed verification");
    Ok(())
}

fn record(root: &Path, instance: Uuid, sha: &str) -> Result<()> {
    registry::write_json(&root.join(REGISTRATION), &json!({"instance":instance,"sha256":sha}))?;
    checkpoint("registration");
    Ok(())
}

fn verify_pair(root: &Path, id: Uuid, permitted: &[&str]) -> Result<()> {
    let record: Value = registry::read_json(&root.join(REGISTRATION))?;
    let actual = digest(&read_binary(&binary(root))?);
    let registered = record["sha256"].as_str().context("Missing Agent fingerprint")?;
    ensure!(record["instance"] == id.to_string() && permitted.contains(&registered)
        && permitted.contains(&actual.as_str()), "Unrecognized Agent pair; preserving local files");
    if exists(&root.join(ENABLED))? {
        let marker: Value = registry::read_json(&root.join(ENABLED))?;
        ensure!(marker["instance"] == id.to_string(), "Unexpected Agent marker");
    }
    Ok(())
}

pub(super) fn read(root: &Path, id: Uuid) -> Result<Option<Refresh>> {
    let path = root.join(JOURNAL);
    if !exists(&path)? { return Ok(None); }
    let tx: Refresh = registry::read_json(&path)?;
    let valid = |s: &str| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase());
    ensure!(tx.version == 1 && tx.instance == id && !tx.attempt.is_nil() && valid(&tx.previous)
        && valid(&tx.candidate), "Invalid Agent recovery record");
    Ok(Some(tx))
}

pub(super) trait Host {
    fn stop(&self) -> Result<()>;
    fn start(&self) -> Result<()>;
    fn running(&self) -> Result<bool>;
}

impl Refresh {
    pub(super) fn pending(&self) -> bool {
        !matches!(self.phase, Phase::Committed | Phase::Restored)
    }

    pub(super) fn verify_selected(&self, root: &Path) -> Result<()> {
        let expected = match self.phase {
            Phase::Committed => &self.candidate,
            Phase::Restored => &self.previous,
            _ => anyhow::bail!("Outstanding Agent maintenance"),
        };
        verify_pair(root, self.instance, &[expected])
    }

    pub(super) fn status(&self) -> &'static str {
        match self.phase {
            Phase::Committed => "Last refresh verified and started",
            Phase::Restored => "Last refresh rolled back to the previous Agent",
            _ => "Recovery pending. Reopen Manager after the active operation finishes.",
        }
    }

    fn save(&mut self, root: &Path, phase: Phase) -> Result<()> {
        self.phase = phase;
        registry::write_json(&root.join(JOURNAL), self)?;
        checkpoint(match phase {
            Phase::Prepared => "prepared", Phase::Stopping => "stopping", Phase::Stopped => "stopped",
            Phase::Authorized => "authorized", Phase::Installed => "installed", Phase::Starting => "starting",
            Phase::Restoring => "restoring", Phase::Restored => "restored", Phase::Committed => "committed",
        });
        Ok(())
    }

    fn backup(&self, root: &Path) -> Result<()> {
        let previous = read_binary(&binary(root))?;
        ensure!(digest(&previous) == self.previous, "Agent changed during backup");
        registry::write(&root.join(PREVIOUS), &previous)?;
        checkpoint("backup");
        ensure!(verification::hash(&root.join(PREVIOUS))? == self.previous, "Agent backup mismatch");
        Ok(())
    }

    fn ready(&self) -> Value {
        json!({"instance": self.instance, "attempt": self.attempt, "sha256": self.candidate})
    }

    fn wait_ready(&self, root: &Path, host: &impl Host) -> Result<()> {
        let deadline = Instant::now() + Duration::from_secs(16);
        let path = root.join(READY);
        loop {
            ensure!(host.running()?, "New Agent stopped before verification");
            if exists(&path)? && registry::read_json::<Value>(&path)? == self.ready() {
                verify_pair(root, self.instance, &[&self.candidate])?;
                ensure!(exists(&root.join(ENABLED))?, "Agent no longer enabled");
                return Ok(());
            }
            ensure!(Instant::now() < deadline, "New Agent did not confirm local application connectivity");
            thread::sleep(Duration::from_millis(100));
        }
    }

    pub(super) fn recover(&mut self, root: &Path, host: &impl Host) -> Result<()> {
        if !self.pending() { return Ok(()); }
        if matches!(self.phase, Phase::Prepared | Phase::Stopping | Phase::Stopped) {
            verify_pair(root, self.instance, &[&self.previous])?;
        } else {
            // Between two atomic renames the registration and executable may differ.
            verify_pair(root, self.instance, &[&self.previous, &self.candidate])?;
        }
        if self.phase == Phase::Prepared { self.backup(root)?; }
        let previous = read_binary(&root.join(PREVIOUS))?;
        ensure!(digest(&previous) == self.previous, "Unverified Agent backup; recovery stopped");
        self.save(root, Phase::Restoring)?;
        host.stop()?;
        install(&binary(root), &previous, &self.previous)?;
        record(root, self.instance, &self.previous)?;
        verify_pair(root, self.instance, &[&self.previous])?;
        host.start()?;
        ensure!(host.running()? && exists(&root.join(ENABLED))?, "Restored Agent failed to start");
        self.save(root, Phase::Restored)
    }
}

pub(super) fn replace(
    root: &Path, id: Uuid, replacement: &[u8], host: &impl Host, authorize: impl FnOnce() -> Result<()>,
) -> Result<bool> {
    if let Some(last) = read(root, id)? {
        last.verify_selected(root)?;
    }
    ensure!((1..=MAX_AGENT).contains(&(replacement.len() as u64)), "Invalid Agent candidate");
    ensure!(exists(&root.join(ENABLED))?, "Agent was not enabled");
    let previous = digest(&read_binary(&binary(root))?);
    verify_pair(root, id, &[&previous])?;
    let mut tx = Refresh {
        version: 1, instance: id, attempt: Uuid::new_v4(), previous,
        candidate: digest(replacement), phase: Phase::Prepared,
    };
    tx.save(root, Phase::Prepared)?;
    let result = (|| -> Result<()> {
        tx.backup(root)?;
        tx.save(root, Phase::Stopping)?;
        host.stop()?;
        checkpoint("disabled");
        tx.save(root, Phase::Stopped)?;
        authorize()?;
        tx.save(root, Phase::Authorized)?;
        verify_pair(root, id, &[&tx.previous])?;
        install(&binary(root), replacement, &tx.candidate)?;
        tx.save(root, Phase::Installed)?;
        record(root, id, &tx.candidate)?;
        tx.save(root, Phase::Starting)?;
        host.start()?;
        checkpoint("enabled");
        tx.wait_ready(root, host)?;
        checkpoint("confirmed");
        tx.save(root, Phase::Committed)
    })();
    if let Err(error) = result {
        // A sync error can occur after rename. Let the durable record decide.
        let mut persisted = read(root, id)?.context("Missing Agent maintenance record")?;
        ensure!(persisted.attempt == tx.attempt, "Unexpected Agent maintenance record");
        if persisted.pending() {
            persisted.recover(root, host).context("Agent recovery incomplete; reopen Manager")?;
            return Err(error);
        }
        ensure!(persisted.phase == Phase::Committed, "Agent not committed");
    }
    Ok(tx.previous != tx.candidate)
}

/// The candidate cannot dispatch check/apply commands while the installer is
/// deciding whether to keep it. Older Agents do not acknowledge and time out.
pub(super) fn startup(root: &Path, id: Uuid, sha: &str, validate_poll: impl FnOnce() -> Result<()>) -> Result<()> {
    let Some(tx) = read(root, id)? else { return Ok(()); };
    match tx.phase {
        Phase::Restored => ensure!(tx.previous == sha, "Wrong restored Agent"),
        Phase::Restoring => {
            ensure!(tx.previous == sha, "Wrong restored Agent");
            let deadline = Instant::now() + Duration::from_secs(30);
            loop {
                let current = read(root, id)?.context("Missing Agent maintenance record")?;
                ensure!(current.attempt == tx.attempt && root.join(ENABLED).is_file(), "Agent restoration canceled");
                if current.phase == Phase::Restored { break; }
                ensure!(current.phase == Phase::Restoring && Instant::now() < deadline, "Agent restoration interrupted");
                thread::sleep(Duration::from_millis(100));
            }
        }
        Phase::Committed => ensure!(tx.candidate == sha, "Wrong active Agent"),
        Phase::Starting => {
            ensure!(tx.candidate == sha, "Wrong candidate Agent");
            validate_poll()?;
            registry::write_json(&root.join(READY), &tx.ready())?;
            let deadline = Instant::now() + Duration::from_secs(30);
            loop {
                let current = read(root, id)?.context("Missing Agent maintenance record")?;
                ensure!(current.attempt == tx.attempt && root.join(ENABLED).is_file(), "Agent maintenance canceled");
                if current.phase == Phase::Committed { break; }
                ensure!(current.phase == Phase::Starting && Instant::now() < deadline, "Agent maintenance interrupted");
                thread::sleep(Duration::from_millis(100));
            }
        }
        _ => anyhow::bail!("Agent maintenance is incomplete"),
    }
    Ok(())
}

pub(super) fn remove(root: &Path, id: Uuid) -> Result<()> {
    if let Some(tx) = read(root, id)? {
        ensure!(!tx.pending(), "Outstanding Agent maintenance");
        let previous = root.join(PREVIOUS);
        if exists(&previous)? {
            ensure!(digest(&read_binary(&previous)?) == tx.previous, "Unrecognized Agent backup");
            fs::remove_file(previous)?;
        }
        let ready = root.join(READY);
        if exists(&ready)? {
            let receipt: Value = registry::read_json(&ready)?;
            ensure!(receipt["instance"] == id.to_string(), "Unrecognized Agent receipt");
            fs::remove_file(ready)?;
        }
        fs::remove_file(root.join(JOURNAL))?;
    }
    Ok(())
}

#[cfg(not(test))]
fn checkpoint(_: &str) {}

#[cfg(test)]
thread_local! {
    static CUT: std::cell::Cell<Option<&'static str>> = const { std::cell::Cell::new(None) };
}

#[cfg(test)]
fn checkpoint(name: &str) {
    CUT.with(|cut| {
        if cut.get() == Some(name) {
            cut.set(None);
            panic!("simulated power failure at {name}");
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{cell::Cell, panic::{catch_unwind, AssertUnwindSafe}, sync::mpsc};

    const OLD: &[u8] = b"fixture previous";
    const NEW: &[u8] = b"fixture replacement";

    struct Local {
        dir: tempfile::TempDir,
        id: Uuid,
        healthy: Cell<bool>,
    }

    impl Local {
        fn new() -> Result<Self> {
            let dir = tempfile::tempdir()?;
            let id = Uuid::new_v4();
            install(&binary(dir.path()), OLD, &digest(OLD))?;
            record(dir.path(), id, &digest(OLD))?;
            registry::write_json(&dir.path().join(ENABLED), &json!({"instance":id}))?;
            Ok(Self { dir, id, healthy: Cell::new(true) })
        }

        fn root(&self) -> &Path { self.dir.path() }

        fn state(&self) -> Result<Refresh> {
            read(self.root(), self.id)?.context("Missing fixture journal")
        }

        fn restart(&self) -> Result<()> {
            self.state()?.recover(self.root(), self)
        }

        fn verify(&self, expected: Phase, bytes: &[u8]) -> Result<()> {
            let tx = self.state()?;
            assert_eq!(tx.phase, expected);
            tx.verify_selected(self.root())?;
            assert_eq!(read_binary(&binary(self.root()))?, bytes);
            assert_eq!(read_binary(&self.root().join(PREVIOUS))?, OLD);
            ensure!(self.running()?);
            Ok(())
        }

        fn interrupt(&self, stage: &'static str, recovery: bool) {
            CUT.with(|cut| cut.set(Some(stage)));
            let outcome = catch_unwind(AssertUnwindSafe(|| {
                if recovery { self.restart() }
                else { replace(self.root(), self.id, NEW, self, || Ok(())).map(|_| ()) }
            }));
            assert!(outcome.is_err(), "checkpoint was not reached: {stage}");
            CUT.with(|cut| assert!(cut.get().is_none()));
        }
    }

    impl Host for Local {
        fn stop(&self) -> Result<()> {
            let marker = self.root().join(ENABLED);
            if marker.exists() { fs::remove_file(marker)?; }
            checkpoint("marker_removed");
            Ok(())
        }

        fn start(&self) -> Result<()> {
            let tx = self.state()?;
            registry::write_json(&self.root().join(ENABLED), &json!({"instance":self.id}))?;
            checkpoint("marker_created");
            if tx.phase == Phase::Starting && self.healthy.get() {
                registry::write_json(&self.root().join(READY), &tx.ready())?;
                checkpoint("ready");
            }
            Ok(())
        }

        fn running(&self) -> Result<bool> {
            Ok(self.root().join(ENABLED).is_file() && (self.healthy.get() || self.state()?.phase != Phase::Starting))
        }
    }

    #[test]
    fn every_file_boundary_recovers_the_previous_pair_until_verified_commit() -> Result<()> {
        for stage in ["prepared", "backup", "stopping", "marker_removed", "disabled", "stopped", "authorized",
                      "binary", "permissions", "installed", "registration", "starting", "marker_created",
                      "ready", "enabled", "confirmed", "committed"] {
            let host = Local::new()?;
            host.interrupt(stage, false);
            host.restart()?;
            host.restart()?; // Idempotent when Manager is reopened.
            if stage == "committed" {
                host.verify(Phase::Committed, NEW)?;
            } else {
                host.verify(Phase::Restored, OLD)?;
            }
        }
        Ok(())
    }

    #[test]
    fn restoration_is_restartable_at_every_rename() -> Result<()> {
        for stage in ["restoring", "marker_removed", "binary", "permissions", "registration", "marker_created", "restored"] {
            let host = Local::new()?;
            host.interrupt("confirmed", false);
            host.interrupt(stage, true);
            host.restart()?;
            host.verify(Phase::Restored, OLD)?;
        }
        Ok(())
    }

    #[test]
    fn failed_authorization_and_missing_child_confirmation_do_not_commit() -> Result<()> {
        let host = Local::new()?;
        assert!(replace(host.root(), host.id, NEW, &host, || anyhow::bail!("not signed")).is_err());
        host.verify(Phase::Restored, OLD)?;
        host.healthy.set(false);
        assert!(replace(host.root(), host.id, NEW, &host, || Ok(())).is_err());
        host.verify(Phase::Restored, OLD)?;
        host.healthy.set(true);
        assert!(replace(host.root(), host.id, NEW, &host, || Ok(()))?);
        host.verify(Phase::Committed, NEW)?;
        remove(host.root(), host.id)?;
        assert!(!host.root().join(PREVIOUS).exists() && !host.root().join(READY).exists());
        Ok(())
    }

    #[test]
    fn altered_backup_or_unknown_executable_is_never_selected() -> Result<()> {
        for file in [PREVIOUS, REGISTRATION, "active"] {
            let host = Local::new()?;
            host.interrupt("registration", false);
            assert!(read(host.root(), Uuid::new_v4()).is_err());
            let path = if file == "active" { binary(host.root()) } else { host.root().join(file) };
            registry::write(&path, b"unknown")?;
            assert!(host.restart().is_err());
            assert!(host.state()?.pending());
            assert_eq!(fs::read(path)?, b"unknown");
        }
        Ok(())
    }

    #[test]
    fn stale_receipts_do_not_authorize_another_attempt() -> Result<()> {
        let host = Local::new()?;
        host.interrupt("confirmed", false);
        let previous = host.state()?;
        host.restart()?;
        host.interrupt("starting", false);
        assert_ne!(previous.ready(), host.state()?.ready());
        assert_eq!(
            registry::read_json::<Value>(&host.root().join(READY))?,
            previous.ready()
        );
        host.restart()?;
        host.verify(Phase::Restored, OLD)
    }

    #[test]
    fn candidate_requires_a_fresh_poll_receipt_and_waits_for_commit() -> Result<()> {
        let host = Local::new()?;
        host.interrupt("starting", false);
        let mut tx = host.state()?;
        registry::write_json(&host.root().join(ENABLED), &json!({"instance":host.id}))?;
        assert!(startup(host.root(), host.id, &digest(OLD), || Ok(())).is_err());
        assert!(startup(host.root(), host.id, &digest(NEW), || anyhow::bail!("unavailable")).is_err());
        assert!(!host.root().join(READY).exists());
        let root = host.root();
        let id = host.id;
        thread::scope(|scope| -> Result<()> {
            let (tx_done, rx) = mpsc::channel();
            let child = scope.spawn(move || -> Result<()> {
                startup(root, id, &digest(NEW), || Ok(()))?;
                tx_done.send(())?;
                Ok(())
            });
            tx.wait_ready(root, &host)?;
            assert!(rx.try_recv().is_err());
            tx.save(root, Phase::Committed)?;
            rx.recv_timeout(Duration::from_secs(3))?;
            child.join().unwrap()
        })?;
        host.verify(Phase::Committed, NEW)
    }
}
