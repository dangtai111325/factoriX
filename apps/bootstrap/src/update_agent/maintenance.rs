//! Operator-only maintenance from the active signed installer. Web update requests
//! must never replace host executables or select a package path.
use super::{channel, refresh_journal, ENABLED, IPC_KEY, STATE};
use crate::{
    docker::Docker,
    registry::{self, Installation, Registry},
    release_channel,
    verification::Package,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::path::Path;
use uuid::Uuid;

fn idle(root: &Path) -> Result<()> {
    ensure!(!root.join(registry::UPDATE_JOURNAL_FILE).try_exists()?, "Resolve the outstanding update first");
    let status: Value = registry::read_json(&root.join(STATE))?;
    ensure!(
        matches!(status["phase"].as_str(), Some("idle" | "available" | "failed" | "up_to_date" | "committed" | "rolled_back")),
        "Wait for the current operation or resolve recovery in Manager"
    );
    Ok(())
}

fn verify_target(target: &Value, version: &str, commit: &str, fingerprint: &str) -> Result<()> {
    ensure!(
        target["update_available"] == true
            && target["release_version"] == version
            && target["source_commit"] == commit
            && target["package"]["package_fingerprint"] == fingerprint,
        "Use the complete installer for the pending signed update"
    );
    Ok(())
}

struct Managed<'a> {
    root: &'a Path,
    installation: &'a Installation,
    registry: &'a Registry,
}

impl refresh_journal::Host for Managed<'_> {
    fn stop(&self) -> Result<()> {
        super::stop_agent(self.installation.plan.id, self.root, false)
    }

    fn start(&self) -> Result<()> {
        super::start_agent(self.root, self.installation)
    }

    fn running(&self) -> Result<bool> {
        super::agent_running(self.registry, self.installation.plan.id)
    }
}

pub fn ensure_settled(root: &Path, id: Uuid) -> Result<()> {
    ensure!(
        !refresh_journal::read(root, id)?.is_some_and(|tx| tx.pending()),
        "Agent maintenance interrupted. Reopen Manager before continuing."
    );
    Ok(())
}

pub fn status(root: &Path, id: Uuid) -> Option<&'static str> {
    match refresh_journal::read(root, id) {
        Ok(tx) => tx.map(|state| state.status()),
        Err(_) => Some("Cannot verify Agent maintenance. Inspect this installation."),
    }
}

fn check_instance(root: &Path, installation: &Installation) -> Result<()> {
    ensure!(
        super::configured()? && super::apply_update::agent_manifest(root, installation)?.capabilities.ota,
        "Not an OTA installation"
    );
    registry::no_links(&root.join(IPC_KEY))?;
    super::key(root)?;
    ensure!(!root.join(registry::UPDATE_JOURNAL_FILE).try_exists()?, "Resolve the outstanding app update first");
    Ok(())
}

/// Invoked on Manager open, including when power failed after marker removal.
pub fn resume(r: &Registry, id: Uuid) -> Result<()> {
    let root = r.instance(id);
    if !root.join(ENABLED).is_file() && !refresh_journal::read(&root, id)?.is_some_and(|tx| tx.pending()) {
        return Ok(());
    }
    let _maintenance = r.lock(&format!("agent-maintenance-{id}"))?;
    if let Some(mut tx) = refresh_journal::read(&root, id)? {
        if tx.pending() {
            let _daemon = r.lock("local-daemon")?;
            let _instance = r.lock(&id.to_string())?;
            let i = r.read(id)?;
            check_instance(&root, &i)?;
            return tx.recover(&root, &Managed { root: &root, installation: &i, registry: r });
        }
    }
    if root.join(ENABLED).is_file() {
        // The Agent's normal app reconciliation needs the daemon and instance
        // locks itself, so do not hold them for ordinary Manager startup.
        super::register(&root, &r.read(id)?)?;
    }
    Ok(())
}

pub fn refresh(id: Uuid, package: &Package) -> Result<Value> {
    let r = Registry::open()?;
    let _maintenance = r.lock(&format!("agent-maintenance-{id}"))?;
    let _daemon = r.lock("local-daemon")?;
    let _instance = r.lock(&id.to_string())?;
    let root = r.instance(id);
    let i = r.read(id)?;
    ensure_settled(&root, id)?;
    check_instance(&root, &i)?;
    idle(&root)?;
    let (replacement, fingerprint) = package.launcher_bytes()?;
    let (ch, base) = channel()?;
    let docker = Docker::local()?;
    let manifest = &package.manifest;
    let host = Managed { root: &root, installation: &i, registry: &r };
    let changed = refresh_journal::replace(&root, id, &replacement, &host, || {
        idle(&root)?;
        let target = release_channel::check_verified_update(&docker, &r, id, ch, base)?;
        verify_target(&target, &manifest.version, &manifest.source_commit, &fingerprint)
    }).context("Agent refresh failed. Check the maintenance result in Manager.")?;
    Ok(json!({"instance":id, "agent_version":manifest.version, "changed":changed, "application_version":i.release_version}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn agent_requires_exact_pending_signed_package() {
        let target = json!({"update_available":true,"release_version":"2.0.0","source_commit":"abc","package":{"package_fingerprint":"def"}});
        assert!(verify_target(&target, "2.0.0", "abc", "def").is_ok());
        assert!(verify_target(&target, "2.0.1", "abc", "def").is_err());
        assert!(verify_target(&target, "2.0.0", "xyz", "def").is_err());
        assert!(verify_target(&target, "2.0.0", "abc", "xyz").is_err());
        assert!(verify_target(&json!({"up_to_date":true}), "2.0.0", "abc", "def").is_err());
    }

    #[test]
    fn maintenance_refuses_in_flight_recovery_and_unknown_phases() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        for phase in ["checking","applying","manual_recovery_required","other"] {
            registry::write_json(&root.join(STATE), &json!({"phase":phase}))?;
            assert!(idle(root).is_err());
        }
        registry::write_json(&root.join(STATE), &json!({"phase":"available"}))?;
        idle(root)?;
        registry::write_json(&root.join(registry::UPDATE_JOURNAL_FILE), &json!({}))?;
        assert!(idle(root).is_err());
        Ok(())
    }
}
