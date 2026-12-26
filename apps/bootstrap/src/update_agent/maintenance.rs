//! Operator-only maintenance from the active signed installer. Web update requests
//! must never replace host executables or select a package path.
use super::{binary, channel, register, unregister, ENABLED, IPC_KEY, STATE};
use crate::{
    docker::Docker,
    registry::{self, Registry},
    release_channel,
    verification::Package,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, path::Path};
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

fn write_agent(root: &Path, id: Uuid, bytes: &[u8]) -> Result<()> {
    let path = binary(root);
    registry::write(&path, bytes)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&path, fs::Permissions::from_mode(0o700))?;
    }
    let sha = format!("{:x}", Sha256::digest(bytes));
    ensure!(crate::verification::hash(&path)? == sha, "Agent copy failed verification");
    registry::write_json(&root.join("update-registration.json"), &json!({"instance":id, "sha256":sha}))
}

pub fn refresh(id: Uuid, package: &Package) -> Result<Value> {
    let r = Registry::open()?;
    let _daemon = r.lock("local-daemon")?;
    let _instance = r.lock(&id.to_string())?;
    let root = r.instance(id);
    let i = r.read(id)?;
    ensure!(i.plan.id == id && super::configured()? && super::apply_update::agent_manifest(&root, &i)?.capabilities.ota, "Not an OTA installation");
    registry::no_links(&root.join(IPC_KEY))?;
    super::key(&root)?;
    idle(&root)?;
    let path = binary(&root);
    registry::no_links(&path)?;
    let marker: Value = registry::read_json(&root.join(ENABLED))?;
    let record: Value = registry::read_json(&root.join("update-registration.json"))?;
    ensure!(fs::metadata(&path)?.len() <= 64*1024*1024, "Oversized Agent");
    let previous = fs::read(&path)?;
    ensure!(
        marker["instance"] == id.to_string() && record["instance"] == marker["instance"]
            && record["sha256"] == format!("{:x}", Sha256::digest(&previous)),
        "Unknown installed Agent"
    );
    let (replacement, fingerprint) = package.launcher_bytes()?;
    let (ch, base) = channel()?;
    let docker = Docker::local()?;
    let manifest = &package.manifest;
    let changed = previous != replacement;

    // Quiesce the only consumer of the local update state before checking the
    // signed channel. Restore its marker even on network or verification failure.
    if let Err(error) = unregister(id, &root, false) {
        registry::write_json(&root.join(ENABLED), &marker)?;
        return Err(error);
    }
    let authorize = || -> Result<()> {
        idle(&root)?;
        let target = release_channel::check_verified_update(&docker, &r, id, ch, base)?;
        verify_target(&target, &manifest.version, &manifest.source_commit, &fingerprint)
    };
    if let Err(error) = authorize() {
        register(&root, &i).context("Restart the previous Agent in Manager")?;
        return Err(error);
    }
    if changed {
        if let Err(error) = write_agent(&root, id, &replacement).and_then(|_| register(&root, &i)) {
            unregister(id, &root, false)?;
            write_agent(&root, id, &previous).context("Failed to restore the previous Agent")?;
            register(&root, &i).context("Restart the restored Agent in Manager")?;
            return Err(error);
        }
    } else {
        register(&root, &i)?;
    }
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
