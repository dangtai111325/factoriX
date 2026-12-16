use serde_json::Value;
use sha2::{Digest, Sha256};
use std::fs;
use std::path::PathBuf;
use std::process::Command;

const VERSION: &str = "1.0.0-beta.1";

fn fixtures_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/tuf")
}

fn bin() -> &'static str {
    env!("CARGO_BIN_EXE_factorixctl")
}

fn run(args: &[&str]) -> std::process::Output {
    Command::new(bin())
        .args(args)
        .output()
        .expect("factorixctl should run")
}

#[test]
fn update_check_help_lists_command_and_preserves_existing_cli() {
    let top = run(&["--help"]);
    assert!(top.status.success(), "stderr: {}", String::from_utf8_lossy(&top.stderr));
    let top_text = String::from_utf8_lossy(&top.stdout);
    assert!(top_text.contains("update"));
    assert!(top_text.contains("setup"));
    assert!(top_text.contains("manager"));

    let help = run(&["update", "check", "--help"]);
    assert!(help.status.success(), "stderr: {}", String::from_utf8_lossy(&help.stderr));
    let help_text = String::from_utf8_lossy(&help.stdout);
    for flag in [
        "--channel",
        "--repository",
        "--root",
        "--state-dir",
        "--artifact-out",
        "--stage-image",
        "--installed-version",
        "--current-channel",
    ] {
        assert!(help_text.contains(flag), "missing flag {flag} in:\n{help_text}");
    }
    assert!(help_text.contains("never apply authority"));
    assert!(help_text.contains("does not grant update or apply authority"));
    assert!(help_text.contains("offline inspection"));
    assert!(help_text.contains("Docker cache only"));
}

#[test]
fn cli_update_check_plans_and_stages_artifact() {
    let temp = tempfile::tempdir().unwrap();
    let state_dir = temp.path().join("state");
    let artifact_dir = temp.path().join("artifacts");
    let repository = fixtures_root().join("staging_v1");
    let root = fixtures_root().join("trusted/staging-root.json");

    let output = run(&[
        "--json",
        "update",
        "check",
        "--channel",
        "staging",
        "--repository",
        repository.to_str().unwrap(),
        "--root",
        root.to_str().unwrap(),
        "--state-dir",
        state_dir.to_str().unwrap(),
        "--installed-version",
        "0.9.0",
        "--current-channel",
        "staging",
    ]);
    assert!(
        output.status.success(),
        "stdout: {}\nstderr: {}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    let plan: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(plan["verified"], true);
    assert_eq!(plan["metadata_verified"], true);
    assert_eq!(plan["fresh"], true);
    assert_eq!(plan["channel"], "staging");
    assert_eq!(plan["action"], "publish");
    assert_eq!(plan["version"], VERSION);
    assert_eq!(plan["update_available"], true);
    assert_eq!(plan["version_relation"], "newer");
    assert_eq!(plan["apply_authorized"], false);
    assert_eq!(plan["installed_version"], "0.9.0");
    assert_eq!(plan["current_channel"], "staging");
    assert_eq!(plan["artifact_verified"], false);
    assert!(plan["package_provenance"].is_null());
    assert_eq!(plan["package_provenance_verified"], false);

    let planned = run(&[
        "update",
        "check",
        "--channel",
        "staging",
        "--repository",
        repository.to_str().unwrap(),
        "--root",
        root.to_str().unwrap(),
        "--state-dir",
        state_dir.to_str().unwrap(),
        "--artifact-out",
        artifact_dir.to_str().unwrap(),
        "--installed-version",
        VERSION,
        "--current-channel",
        "staging",
    ]);
    assert!(
        planned.status.success(),
        "stdout: {}\nstderr: {}",
        String::from_utf8_lossy(&planned.stdout),
        String::from_utf8_lossy(&planned.stderr)
    );
    let staged: Value = serde_json::from_slice(&planned.stdout).unwrap();
    assert_eq!(staged["artifact_verified"], true);
    assert_eq!(staged["update_available"], false);
    assert_eq!(staged["version_relation"], "same");
    assert_eq!(staged["apply_authorized"], false);
    let staged_path = PathBuf::from(staged["staged_artifact"].as_str().unwrap());
    assert!(staged_path.starts_with(&artifact_dir));
    assert!(staged_path.is_file());
    assert_eq!(
        fs::read(&staged_path).unwrap().len() as u64,
        staged["artifact"]["length"].as_u64().unwrap()
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let dir_mode = fs::symlink_metadata(&artifact_dir).unwrap().permissions().mode();
        let file_mode = fs::symlink_metadata(&staged_path).unwrap().permissions().mode();
        assert_eq!(dir_mode & 0o077, 0);
        assert_eq!(file_mode & 0o077, 0);
    }
}

#[test]
fn cli_update_check_rejects_stable_invalid_schema_and_exits_nonzero() {
    let temp = tempfile::tempdir().unwrap();
    let state_dir = temp.path().join("state");
    let repository = fixtures_root().join("staging_v1");
    let root = fixtures_root().join("trusted/staging-root.json");

    let stable = run(&[
        "update",
        "check",
        "--channel",
        "stable",
        "--repository",
        repository.to_str().unwrap(),
        "--root",
        root.to_str().unwrap(),
        "--state-dir",
        state_dir.to_str().unwrap(),
    ]);
    assert!(!stable.status.success());
    assert!(String::from_utf8_lossy(&stable.stderr).contains("stable"));

    let bad_schema_repository = fixtures_root().join("bad_unknown_field");
    let bad_schema_root = fixtures_root().join("trusted/bad_unknown_field-root.json");
    let bad_schema = run(&[
        "update",
        "check",
        "--channel",
        "staging",
        "--repository",
        bad_schema_repository.to_str().unwrap(),
        "--root",
        bad_schema_root.to_str().unwrap(),
        "--state-dir",
        state_dir.to_str().unwrap(),
    ]);
    assert!(!bad_schema.status.success());
    let stderr = String::from_utf8_lossy(&bad_schema.stderr);
    assert!(stderr.contains("FactoriX:"), "stderr: {stderr}");
    assert!(bad_schema.stdout.is_empty());

    // Tampered pinned root must fail non-zero too.
    let tampered_root = temp.path().join("tampered-root.json");
    let mut root_bytes = fs::read(&root).unwrap();
    let middle = root_bytes.len() / 2;
    root_bytes[middle] ^= 0x01;
    fs::write(&tampered_root, root_bytes).unwrap();
    let tampered = run(&[
        "update",
        "check",
        "--channel",
        "staging",
        "--repository",
        repository.to_str().unwrap(),
        "--root",
        tampered_root.to_str().unwrap(),
        "--state-dir",
        temp.path().join("state-tampered").to_str().unwrap(),
    ]);
    assert!(!tampered.status.success());
    assert!(String::from_utf8_lossy(&tampered.stderr).contains("FactoriX:"));
}

#[test]
fn cli_update_inspect_installed_help_and_required_instance() {
    let top = run(&["update", "--help"]);
    assert!(top.status.success(), "stderr: {}", String::from_utf8_lossy(&top.stderr));
    assert!(String::from_utf8_lossy(&top.stdout).contains("inspect-installed"));

    let help = run(&["update", "inspect-installed", "--help"]);
    assert!(help.status.success(), "stderr: {}", String::from_utf8_lossy(&help.stderr));
    let help_text = String::from_utf8_lossy(&help.stdout);
    assert!(help_text.contains("--instance"), "missing --instance in:\n{help_text}");
    assert!(help_text.contains("Read local installation structure without authorizing an update"));
    assert!(help_text.contains("--instance"));

    let missing = run(&["update", "inspect-installed"]);
    assert!(!missing.status.success());
    assert!(String::from_utf8_lossy(&missing.stderr).contains("--instance"));
}


#[test]
fn cli_stage_image_requires_forward_hint_and_rejects_unverified_or_withdrawn_releases() {
    let temp = tempfile::tempdir().unwrap();
    let root = fixtures_root().join("trusted/staging-root.json");

    let missing = run(&[
        "update", "check", "--channel", "staging",
        "--repository", fixtures_root().join("staging_v1").to_str().unwrap(),
        "--root", root.to_str().unwrap(),
        "--state-dir", temp.path().join("state-missing").to_str().unwrap(),
        "--stage-image",
    ]);
    assert!(!missing.status.success());
    assert!(String::from_utf8_lossy(&missing.stderr).contains("--installed-version"));
    assert!(missing.stdout.is_empty());

    let conflict = run(&[
        "update", "check", "--channel", "staging",
        "--repository", fixtures_root().join("staging_v1").to_str().unwrap(),
        "--root", root.to_str().unwrap(),
        "--state-dir", temp.path().join("state-conflict").to_str().unwrap(),
        "--artifact-out", temp.path().join("unused-artifact").to_str().unwrap(),
        "--installed-version", "0.9.0",
        "--stage-image",
    ]);
    assert!(!conflict.status.success());
    assert!(String::from_utf8_lossy(&conflict.stderr).contains("cannot be used with"));
    assert!(conflict.stdout.is_empty());
    assert!(!temp.path().join("unused-artifact").exists());

    for (label, installed, expected) in [
        ("same", "1.0.0-beta.1", "strictly newer"),
        ("older", "1.0.0-beta.2", "strictly newer"),
        ("legacy", "0.9.0", "signed remote OCI metadata"),
    ] {
        let state = temp.path().join(format!("state-{label}"));
        let output = run(&[
            "--json", "update", "check", "--channel", "staging",
            "--repository", fixtures_root().join("staging_v1").to_str().unwrap(),
            "--root", root.to_str().unwrap(),
            "--state-dir", state.to_str().unwrap(),
            "--installed-version", installed,
            "--stage-image",
        ]);
        assert!(!output.status.success(), "{label}: unexpected success");
        assert!(output.stdout.is_empty(), "{label}: unexpected stdout");
        assert!(String::from_utf8_lossy(&output.stderr).contains(expected), "{label}: {}", String::from_utf8_lossy(&output.stderr));
    }

    let withdrawn = run(&[
        "--json", "update", "check", "--channel", "staging",
        "--repository", fixtures_root().join("withdrawn").to_str().unwrap(),
        "--root", root.to_str().unwrap(),
        "--state-dir", temp.path().join("state-withdrawn").to_str().unwrap(),
        "--installed-version", "0.9.0",
        "--stage-image",
    ]);
    assert!(!withdrawn.status.success());
    assert!(withdrawn.stdout.is_empty());
    assert!(String::from_utf8_lossy(&withdrawn.stderr).contains("withdrawn"));

    let mismatch = run(&[
        "--json", "update", "check", "--channel", "staging",
        "--repository", fixtures_root().join("staging_v1").to_str().unwrap(),
        "--root", root.to_str().unwrap(),
        "--state-dir", temp.path().join("state-mismatch").to_str().unwrap(),
        "--installed-version", "0.9.0",
        "--current-channel", "internal",
        "--stage-image",
    ]);
    assert!(!mismatch.status.success());
    assert!(mismatch.stdout.is_empty());
    assert!(String::from_utf8_lossy(&mismatch.stderr).contains("must match --channel"));
}

#[test]
fn cli_verify_installed_source_is_explicit_and_rejects_unverified_source_before_docker() {
    let top = run(&["update", "--help"]);
    assert!(top.status.success(), "stderr: {}", String::from_utf8_lossy(&top.stderr));
    assert!(String::from_utf8_lossy(&top.stdout).contains("verify-installed-source"));

    let help = run(&["update", "verify-installed-source", "--help"]);
    assert!(help.status.success(), "stderr: {}", String::from_utf8_lossy(&help.stderr));
    let help_text = String::from_utf8_lossy(&help.stdout);
    for flag in ["--instance", "--channel", "--repository", "--root"] {
        assert!(help_text.contains(flag), "missing flag {flag} in:\n{help_text}");
    }

    let missing = run(&["update", "verify-installed-source"]);
    assert!(!missing.status.success());
    assert!(String::from_utf8_lossy(&missing.stderr).contains("--instance"));

    let temp = tempfile::tempdir().unwrap();
    let output = run(&[
        "--json", "update", "verify-installed-source",
        "--instance", "11111111-1111-4111-8111-111111111111",
        "--channel", "staging",
        "--repository", fixtures_root().join("staging_v1").to_str().unwrap(),
        "--root", fixtures_root().join("trusted/staging-root.json").to_str().unwrap(),
    ]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(
        String::from_utf8_lossy(&output.stderr).contains("no active schema 2 release with package provenance"),
        "stderr: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let _ = temp;
}

#[test]
fn cli_trust_anchor_status_matches_committed_pin_without_update_authority() {
    let output = run(&["--json", "update", "trust-anchor"]);
    assert!(output.status.success(), "stderr: {}", String::from_utf8_lossy(&output.stderr));
    let status: Value = serde_json::from_slice(&output.stdout).unwrap();
    let embedded = include_bytes!("../src/ota-trust-root.json");
    let object = status.as_object().unwrap();
    assert_eq!(object.len(), 4);
    assert_eq!(status["source"], "embedded_build");
    assert_eq!(status["apply_authorized"], false);
    if embedded.trim_ascii() == b"null" {
        assert_eq!(status["configured"], false);
        assert!(status["root_sha256"].is_null());
    } else {
        assert_eq!(status["configured"], true);
        assert_eq!(status["root_sha256"], hex::encode(Sha256::digest(embedded)));
    }
}

#[test]
fn cli_verify_installed_source_defaults_to_embedded_pin_without_fallback() {
    let temp = tempfile::tempdir().unwrap();
    let empty_repository = temp.path().join("empty-repository");
    fs::create_dir_all(&empty_repository).unwrap();
    let output = run(&[
        "--json", "update", "verify-installed-source",
        "--instance", "11111111-1111-4111-8111-111111111111",
        "--channel", "staging",
        "--repository", empty_repository.to_str().unwrap(),
    ]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    let stderr = String::from_utf8_lossy(&output.stderr);
    let embedded = include_bytes!("../src/ota-trust-root.json");
    if embedded.trim_ascii() == b"null" {
        assert!(stderr.contains("No public OTA root is embedded in this build"), "stderr: {stderr}");
    } else {
        assert!(!stderr.contains("No public OTA root is embedded"), "stderr: {stderr}");
        let lower = stderr.to_lowercase();
        assert!(lower.contains("metadata") || lower.contains("tuf"), "stderr: {stderr}");
    }
    assert!(!stderr.contains("Docker"));
}

#[test]
fn cli_verify_installation_media_uses_embedded_root_only_and_rejects_untrusted_before_file() {
    let top = run(&["update", "--help"]);
    assert!(top.status.success(), "stderr: {}", String::from_utf8_lossy(&top.stderr));
    assert!(String::from_utf8_lossy(&top.stdout).contains("verify-installation-media"));
    let help = run(&["update", "verify-installation-media", "--help"]);
    assert!(help.status.success(), "stderr: {}", String::from_utf8_lossy(&help.stderr));
    let help_text = String::from_utf8_lossy(&help.stdout);
    for flag in ["--channel", "--repository", "--zip"] {
        assert!(help_text.contains(flag), "missing flag {flag} in:\n{help_text}");
    }
    for forbidden in ["--root", "--state-dir", "--stage-image"] {
        assert!(!help_text.contains(forbidden), "unexpected flag {forbidden} in:\n{help_text}");
    }

    let missing = run(&["update", "verify-installation-media", "--channel", "staging"]);
    assert!(!missing.status.success());
    assert!(String::from_utf8_lossy(&missing.stderr).contains("--repository"));

    let temp = tempfile::tempdir().unwrap();
    let missing_zip = temp.path().join("missing-media.zip");
    let output = run(&[
        "--json", "update", "verify-installation-media",
        "--channel", "staging",
        "--repository", fixtures_root().join("staging_v1").to_str().unwrap(),
        "--zip", missing_zip.to_str().unwrap(),
    ]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    let stderr = String::from_utf8_lossy(&output.stderr);
    let lower = stderr.to_lowercase();
    assert!(!lower.contains("installer media"), "stderr: {stderr}");
    assert!(!stderr.contains("Docker"), "stderr: {stderr}");
    let embedded = include_bytes!("../src/ota-trust-root.json");
    if embedded.trim_ascii() == b"null" {
        assert!(stderr.contains("No public OTA root is embedded in this build"), "stderr: {stderr}");
    } else {
        assert!(!stderr.contains("No public OTA root is embedded"), "stderr: {stderr}");
        assert!(lower.contains("metadata") || lower.contains("tuf"), "stderr: {stderr}");
    }
}
