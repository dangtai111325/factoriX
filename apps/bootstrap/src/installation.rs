use crate::{
    configuration::Plan,
    docker::Docker,
    host,
    journal::Journal,
    lifecycle, preflight, provisioning,
    registry::{self, Installation, Registry},
    release_channel::VerifiedInstallationSource,
    verification::{self, Package},
};
use anyhow::{Context, ensure, Result};
use serde_json::{json, Value};
use std::{
    fs,
    path::Path,
};
use uuid::Uuid;

pub fn cancel_boundary(root: &Path, j: &mut Journal) -> Result<()> {
    check_boundary(root, j, false)
}

pub fn check_boundary(root: &Path, j: &mut Journal, last: bool) -> Result<()> {
    if crate::cancellation::boundary(j.deployment_id, last)? {
        j.state = "CANCELLED".into();
        j.stage(root, "CancelledAtSafeBoundary")?;
        return Err(crate::cancellation::Cancelled.into());
    }
    Ok(())
}

pub fn install(d: &Docker, r: &Registry, p: &Package, plan: Plan) -> Result<Value> {
    ensure!(
        p.fingerprint()? == plan.package_sha256,
        "Package changed since plan review"
    );
    ensure!(
        !preflight::blocked(&preflight::report(d, &p.root)?),
        "Preflight has unresolved required checks"
    );
    r.init()?;
    let _daemon = r.lock("local-daemon")?;
    let _instance = r.lock(&plan.id.to_string())?;
    plan.recheck(d)?;
    // Do not create another installation if the index cannot safely be rebuilt.
    r.list()?;
    let manager = r.install_manager()?;
    let root = r.instance(plan.id);
    ensure!(
        !root.exists(),
        "This plan was previously started; resume its operation instead"
    );
    let package_compose = fs::read_to_string(p.root.join("deployment/compose.yaml"))
        .context("Package Compose file is unavailable")?;
    provisioning::validate_packaged_compose(&package_compose)?;
    host::secure_dir(&root)?;
    let mut j = Journal::new(&plan, "install")?;
    j.save(&root)?;
    registry::write(
        &root.join("compose.yaml"),
        &fs::read(p.root.join("deployment/compose.yaml"))?,
    )?;
    registry::write(
        &root.join("release-manifest.json"),
        &fs::read(p.root.join("release/manifest.json"))?,
    )?;
    let mut env = provisioning::environment_checked(&plan, &p.manifest)?;
    if !env.ends_with('\n') { env.push('\n'); }
    env.push_str(&format!("FX_PROVISIONING_ID={}\n", j.operation_id));
    env.push_str("FX_APP_SECRET_FILES=1\n");
    registry::write(&root.join("installation.env"), env.as_bytes())?;
    let recorded_env = verification::deployment_env(&root)?;
    provisioning::write_runtime_secret_files(&root, &recorded_env)?;
    if p.manifest.capabilities.ota {
        crate::update_agent::provision(&root)?;
    }
    let mut i = Installation {
        schema_version: 1,
        plan,
        release_version: p.manifest.version.clone(),
        state: "INSTALLING".into(),
        compose_sha256: verification::hash(&root.join("compose.yaml"))?,
        env_sha256: verification::hash(&root.join("installation.env"))?,
        manifest_sha256: verification::hash(&root.join("release-manifest.json"))?,
    };
    registry::write_json(&root.join("installation.json"), &i)?;
    r.update_index()?;
    let mut result = run_setup(d, &root, &mut i, &mut j, Some(p), true)?;
    result["manager_path"] = json!(manager);
    Ok(result)
}

fn run_setup(
    d: &Docker,
    root: &Path,
    i: &mut Installation,
    j: &mut Journal,
    package: Option<&Package>,
    fresh: bool,
) -> Result<Value> {
    let mut ota_enabled = false;
    let result = (|| {
        let m = lifecycle::manifest(root, i)?;
        ota_enabled = m.capabilities.ota;
        d.check_identity()?;
        if let Some(package) = package {
            ensure!(
                package.fingerprint()? == i.plan.package_sha256,
                "Repair and resume require the exact original release package"
            );
            cancel_boundary(root, j)?;
            j.stage(root, "ImportingImages")?;
            package.load(d)?;
        }
        lifecycle::assert_images(d, &m)?;
        cancel_boundary(root, j)?;
        j.stage(root, "Provisioning")?;
        lifecycle::provision(d, root, i, j, fresh)?;
        let bootstrap = if fresh {
            lifecycle::DatabaseBootstrap::FreshInstall
        } else {
            lifecycle::DatabaseBootstrap::VerifyOnly
        };
        lifecycle::start(d, root, i, j, bootstrap)
    })();
    let output = finish(root, i, j, result)?;
    if ota_enabled && matches!(i.state.as_str(), "READY" | "AWAITING_FIRST_RUN") {
        crate::update_agent::register(root, i)?;
    }
    Ok(output)
}

fn finish(
    root: &Path,
    i: &mut Installation,
    j: &mut Journal,
    result: Result<Value>,
) -> Result<Value> {
    match result {
        Ok(mut out) => {
            i.state = out["state"]
                .as_str()
                .unwrap_or("VERIFICATION_INCOMPLETE")
                .into();
            registry::write_json(&root.join("installation.json"), i)?;
            out["instance"] = json!(i.plan.id);
            Ok(out)
        }
        Err(e) => {
            i.state = "RECOVERY_REQUIRED".into();
            if j.state != "CANCELLED" {
                j.state = "FAILED".into();
            }
            j.save(root)?;
            registry::write_json(&root.join("installation.json"), i)?;
            Err(e.context(format!(
                "Instance {} needs recovery at {}",
                i.plan.id, j.stage
            )))
        }
    }
}

pub fn current(d: &Docker, r: &Registry, id: Uuid) -> Result<(Installation, Journal)> {
    let i = r.read(id)?;
    ensure!(
        i.plan.daemon_id == d.id,
        "Installation belongs to another Docker daemon"
    );
    let root = r.instance(id);
    let j = Journal::read(&root, &i.plan)?;
    Ok((i, j))
}

fn is_full_lower_hex(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn is_image_id(value: &str) -> bool {
    value
        .strip_prefix("sha256:")
        .is_some_and(is_full_lower_hex)
}

/// Read local installation structure without authorizing an update or mutating host state.
pub fn inspect_update_baseline(d: &Docker, r: &Registry, id: Uuid) -> Result<Value> {
    let (out, _, _) = inspect_baseline(d, r, id)?;
    Ok(out)
}

fn inspect_baseline(d: &Docker, r: &Registry, id: Uuid) -> Result<(Value, Installation, verification::Manifest)> {
    let (i, j) = current(d, r, id)?;
    let root = r.instance(id);
    let m = lifecycle::manifest(&root, &i)?;
    m.validate()?;
    ensure!(
        m.version == i.release_version,
        "Installed manifest version differs from installation record"
    );
    ensure!(
        j.kind == "install"
            && j.state == "COMPLETE"
            && !j.intended_resources.contains_key("compose-up"),
        "Installation is not a completed install; no update baseline observed"
    );
    for svc in lifecycle::SERVICES {
        let recorded = j
            .owned_resources
            .get(&format!("container:{svc}"))
            .ok_or_else(|| {
                anyhow::anyhow!("Completed installation has no recorded container identity for {svc}")
            })?;
        ensure!(
            is_full_lower_hex(recorded),
            "Recorded container identity for {svc} is not a full immutable ID"
        );
    }
    let observed = lifecycle::inspect_installed_containers(d, &root, &i, &j, &m)?;
    ensure!(
        observed.len() == lifecycle::SERVICES.len(),
        "Expected four owned service containers"
    );
    let mut services = serde_json::Map::new();
    for svc in lifecycle::SERVICES {
        let (container_id, image_id) = observed
            .get(svc)
            .ok_or_else(|| anyhow::anyhow!("Observed installation is missing service {svc}"))?;
        ensure!(
            is_full_lower_hex(container_id),
            "Observed container identity for {svc} is not a full immutable ID"
        );
        ensure!(
            is_image_id(image_id),
            "Observed image identity for {svc} is not a sha256 digest"
        );
        ensure!(
            j.owned_resources.get(&format!("container:{svc}")).map(String::as_str)
                == Some(container_id.as_str()),
            "Observed container identity differs from recorded installation for {svc}"
        );
        let approved = m
            .images
            .get(svc)
            .ok_or_else(|| anyhow::anyhow!("Manifest has no image for {svc}"))?;
        ensure!(
            approved.matches_engine_id(image_id),
            "Observed service image differs from installed manifest for {svc}"
        );
        services.insert(
            (*svc).to_string(),
            json!({"container_id": container_id, "image_id": image_id}),
        );
    }
    d.check_identity()?;
    Ok((
        json!({
            "schema_version": 1,
            "instance": i.plan.id,
            "project": i.plan.project,
            "provisioning_id": j.operation_id,
            "release_version": i.release_version,
            "source_commit": m.source_commit,
            "manifest_schema_head": m.alembic_head,
            "services": services,
            "publisher_authenticity_verified": false,
            "schema_runtime_verified": false,
            "apply_authorized": false,
        }),
        i,
        m,
    ))
}

/// Compare the observed installed structure with a signed source using either
/// the build's embedded public root or an explicit diagnostic caller root.
///
/// Read-only diagnostic only: no enrollment, update freshness, database readiness or apply authority.
pub fn verify_installed_source(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    source: &VerifiedInstallationSource,
) -> Result<Value> {
    let (mut out, installation, manifest) = inspect_baseline(d, r, id)?;
    ensure!(
        manifest.schema_version == 2 && manifest.is_online(),
        "Installed source verification requires an online-dependency installation (schema 2)"
    );
    ensure!(
        manifest.version == source.version,
        "Installed release version does not match signed source"
    );
    ensure!(
        manifest.source_commit == source.source_commit,
        "Installed source commit does not match signed source"
    );
    let provenance = &source.package_provenance;
    ensure!(
        installation.manifest_sha256 == provenance.manifest_sha256,
        "Installed release manifest hash does not match signed package provenance"
    );
    ensure!(
        installation.compose_sha256 == provenance.compose_sha256,
        "Installed Compose hash does not match signed package provenance"
    );
    ensure!(
        installation.plan.package_sha256 == provenance.package_fingerprint,
        "Installed package fingerprint does not match signed package provenance"
    );
    let app = manifest
        .images
        .get("app")
        .context("Installed manifest has no application image")?;
    ensure!(
        app.alias == source.local_image_reference,
        "Installed application image alias does not match signed local OCI metadata"
    );
    ensure!(
        app.image_id == source.local_config_identity,
        "Installed application config identity does not match signed local OCI metadata"
    );
    ensure!(
        app.manifest_digest.as_deref() == Some(source.local_manifest_digest.as_str()),
        "Installed application manifest digest does not match signed local OCI metadata"
    );
    out["signed_source_match"] = json!({
        "status": "match",
        "release_version": manifest.version.clone(),
        "source_commit": manifest.source_commit.clone(),
        "signed_artifact_sha256": provenance.artifact_sha256.clone(),
        "root_source": source.root_source,
        "original_zip_reverified": false,
        "installed_state_freshness_verified": false,
    });
    Ok(out)
}

pub fn instance_view(i: &Installation) -> Value {
    json!({"instance":i.plan.id,"id":i.plan.id,"label":i.plan.settings.label,"state":i.state,"version":i.release_version,"url":i.plan.url,"project":i.plan.project,"http_port":i.plan.http_port,"https_port":i.plan.https_port})
}

fn first_run_proof(key: &str, origin: &str, issued: i64, nonce: &str) -> String {
    let message = format!("factorix-first-run-v1\n{issued}\n{nonce}\n{origin}");
    let key = ring::hmac::Key::new(ring::hmac::HMAC_SHA256, key.as_bytes());
    let tag = ring::hmac::sign(&key, message.as_bytes());
    format!("v1.{issued}.{nonce}.{}", hex::encode(tag.as_ref()))
}

pub fn start_first_run(d: &Docker, r: &Registry, id: Uuid) -> Result<Value> {
    let (i, j) = current(d, r, id)?;
    let root = r.instance(id);
    let state = lifecycle::verify(d, &root, &i, &j)?;
    if state["state"] == "READY" {
        return Ok(json!({"already_initialized": true, "url": i.plan.url}));
    }
    ensure!(state["state"] == "AWAITING_FIRST_RUN", "First-run setup is not available in this state");
    let origin = i.plan.url.trim_end_matches('/');
    let url = reqwest::Url::parse(origin).context("Invalid installation origin")?;
    ensure!(url.path() == "/" && url.username().is_empty() && url.password().is_none()
        && url.query().is_none() && url.fragment().is_none(), "Invalid installation origin");
    ensure!(url.scheme() == "https" || (url.scheme() == "http" && url.host_str() == Some("127.0.0.1")),
        "First-run setup requires local-only HTTP or verified HTTPS");
    let env = verification::deployment_env(&root)?;
    ensure!(env.get("FACTORIX_WEB_ORIGIN").map(String::as_str) == Some(origin), "Installation origin mismatch");
    let secret = env.get("FACTORIX_BOOTSTRAP_TOKEN").filter(|s| !s.is_empty()).context("Installation authorization is unavailable")?;
    let proof = first_run_proof(secret, origin, jiff::Timestamp::now().as_second(), &Uuid::new_v4().simple().to_string());
    Ok(json!({"url": origin, "proof": proof}))
}

pub fn manage(
    d: &Docker,
    r: &Registry,
    id: Uuid,
    action: &str,
    package: Option<&Package>,
    confirmed_plan: Option<&str>,
    delete_data: bool,
) -> Result<Value> {
    let root = r.instance(id);
    let (mut i, mut j) = current(d, r, id)?;
    match action {
        "status" => return Ok(instance_view(&i)),
        "doctor" | "verify" => {
            let mut o = lifecycle::verify(d, &root, &i, &j)?;
            o["instance"] = json!(id);
            return Ok(o);
        }
        "resources" | "storage" | "cleanup-preview" => {
            let mut o = json!({"instance":id,"resources":j.owned_resources,"protected_volumes":lifecycle::VOLUMES,"estimated_reclaimable":null,"docker_logical_reclaimed":null,"host_free_space_delta":null,"note":"Unknown or persistent resources are protected. No safe cleanup candidate is currently recorded."});
            if action == "storage" {
                // Docker system df traverses unrelated volumes and can block on busy hosts.
                // Capacity is a filesystem property, never an estimate of reclaimable data.
                o["host_available_bytes"] = json!(fs2::available_space(&root)?);
                o["host_capacity_bytes"] = json!(fs2::total_space(&root)?);
                #[cfg(target_os = "linux")]
                {
                    let path = d.run(&["info", "--format", "{{.DockerRootDir}}"], None, 5).ok();
                    let docker_root = path.as_deref().map(str::trim).map(Path::new)
                        .filter(|p| p.is_absolute() && p.is_dir());
                    o["docker_available_bytes"] = json!(docker_root.and_then(|p| fs2::available_space(p).ok()));
                    o["docker_capacity_bytes"] = json!(docker_root.and_then(|p| fs2::total_space(p).ok()));
                }
            }
            return Ok(o);
        }
        "uninstall-preview" => {
            let mut o = lifecycle::uninstall_plan(d, &i, &j, delete_data)?;
            o["fingerprint"] = json!(value_fingerprint(&o)?);
            return Ok(o);
        }
        _ => {}
    }
    let _daemon = r.lock("local-daemon")?;
    let _instance = r.lock(&id.to_string())?;
    crate::update_agent::maintenance::ensure_settled(&root, id)?;
    (i, j) = current(d, r, id)?;
    d.check_identity()?;
    ensure!(
        !j.kind.starts_with("uninstall-") || j.state == "COMPLETE" || action == "uninstall",
        "An uninstall is incomplete; resume the same uninstall mode"
    );
    match action {
        "stop" => {
            lifecycle::stop(d, &root, &mut i, &j)?;
            i.state = "STOPPED".into();
            registry::write_json(&root.join("installation.json"), &i)?;
            Ok(instance_view(&i))
        }
        "start" | "restart" | "repair" | "resume" => {
            // Reject mismatched media before changing the journal or stopping a running app.
            // run_setup checks again immediately before importing the images.
            if let Some(package) = package {
                ensure!(
                    package.fingerprint()? == i.plan.package_sha256,
                    "Repair and resume require the exact original release package"
                );
            }
            if action == "restart" {
                lifecycle::stop(d, &root, &mut i, &j)?;
            }
            let fresh = action == "resume" && j.kind == "install" && j.state != "COMPLETE";
            j.begin_attempt(&root)?;
            run_setup(d, &root, &mut i, &mut j, package, fresh)
        }
        "uninstall" => {
            let o = lifecycle::uninstall_plan(d, &i, &j, delete_data)?;
            ensure!(
                confirmed_plan == Some(value_fingerprint(&o)?.as_str()),
                "Uninstall plan changed or was not confirmed; review again"
            );
            lifecycle::uninstall(d, r, &root, &mut i, &mut j, delete_data)
        }
        "cleanup" => Ok(
            json!({"instance":id,"state":"NO_ELIGIBLE_RESOURCES","removed":[],"protected":j.owned_resources}),
        ),
        _ => anyhow::bail!("Unknown lifecycle action"),
    }
}

pub fn value_fingerprint(v: &Value) -> Result<String> {
    use sha2::{Digest, Sha256};
    Ok(hex::encode(Sha256::digest(serde_json::to_vec(v)?)))
}

#[cfg(test)]
mod tests {
    #[test]
    fn first_run_proof_matches_backend_contract() {
        assert_eq!(super::first_run_proof("synthetic-setup-test-key", "http://127.0.0.1:18980", 1770000000, "0123456789abcdef0123456789abcdef"),
            "v1.1770000000.0123456789abcdef0123456789abcdef.6f44a93a4c5a300043ec52685bde47dff68980edc673d2ed856ae30397d88e40");
    }

    use super::*;
    use crate::configuration::{Plan, Settings};
    use crate::docker::{DockerRunner, Output};
    use crate::journal::Journal;
    use crate::registry;
    use crate::verification::{Image, Manifest};
    use anyhow::Context;
    use std::collections::BTreeMap;
    use std::ffi::OsString;
    use std::fs;
    use std::path::PathBuf;
    use std::sync::{Arc, Mutex};
    use std::time::Duration;

    #[derive(Clone)]
    struct MockContainer {
        id: String,
        service: String,
        image_id: String,
        mounts: Value,
        ports: Value,
        labels: Value,
    }

    struct ObserverDocker {
        daemon_id: String,
        project: String,
        containers: Vec<MockContainer>,
        stop_state: Option<Value>,
        calls: Mutex<Vec<Vec<String>>>,
    }

    impl DockerRunner for ObserverDocker {
        fn invoke(
            &self,
            args: &[OsString],
            input: Option<&[u8]>,
            _timeout: Duration,
        ) -> Result<Output> {
            assert!(input.is_none(), "observer must not send stdin");
            let args: Vec<String> = args
                .iter()
                .map(|arg| arg.to_string_lossy().into_owned())
                .collect();
            self.calls.lock().unwrap().push(args.clone());
            let stdout = match args.first().map(String::as_str) {
                Some("info") => {
                    assert_eq!(args, ["info", "--format", "{{.ID}}"]);
                    format!("{}\n", self.daemon_id)
                }
                Some("ps") => {
                    assert!(args.iter().any(|arg| arg == "-aq"));
                    assert!(args.iter().any(|arg| arg == "--no-trunc"));
                    assert!(args.iter().any(|arg| {
                        arg == &format!("label=com.docker.compose.project={}", self.project)
                    }));
                    self.containers
                        .iter()
                        .map(|container| format!("{}\n", container.id))
                        .collect::<String>()
                }
                Some("stop") if self.stop_state.is_some() => {
                    assert_eq!(&args[..3], &["stop", "--time", "25"]);
                    assert_eq!(_timeout, Duration::from_secs(50));
                    assert!(self.containers.iter().any(|c| c.id == args[3]));
                    args[3].clone()
                }
                Some("container") => {
                    assert_eq!(args.get(1).map(String::as_str), Some("inspect"));
                    assert_eq!(args.get(2).map(String::as_str), Some("--format"));
                    let format = args.get(3).context("missing inspect format")?;
                    let id = args.get(4).context("missing inspect target")?;
                    let container = self
                        .containers
                        .iter()
                        .find(|container| &container.id == id)
                        .ok_or_else(|| anyhow::anyhow!("unknown fixture container"))?;
                    match format.as_str() {
                        "{{json .State}}" if self.stop_state.is_some() => {
                            assert_eq!(container.service, "app");
                            serde_json::to_string(self.stop_state.as_ref().unwrap())?
                        }
                        "{{json .Config.Labels}}" => serde_json::to_string(&container.labels)? + "\n",
                        "{{.Image}}" => format!("{}\n", container.image_id),
                        "{{json .Mounts}}" => serde_json::to_string(&container.mounts)? + "\n",
                        "{{json .HostConfig.PortBindings}}" => {
                            serde_json::to_string(&container.ports)? + "\n"
                        }
                        other => panic!("unexpected container inspect format {other}"),
                    }
                }
                other => panic!("unexpected observer Docker command {other:?}: {args:?}"),
            };
            Ok(Output {
                success: true,
                stdout: stdout.into_bytes(),
            })
        }
    }

    struct TestInstall {
        _dir: tempfile::TempDir,
        registry: Registry,
        id: Uuid,
        root: PathBuf,
        installation: Installation,
        journal: Journal,
        containers: Vec<MockContainer>,
    }

    impl TestInstall {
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
            let version = "1.0.0-beta.1";
            registry::write(&root.join("compose.yaml"), b"name: fixture\n")?;
            let secret_env = [
                ("FACTORIX_DATABASE_URL", "synthetic-app-secret-db-url"),
                ("FACTORIX_RABBITMQ_URL", "synthetic-app-secret-mq-url"),
                ("FACTORIX_TDENGINE_DSN", "synthetic-app-secret-td-dsn"),
                ("FACTORIX_DATA_KEY", "synthetic-app-secret-data-key"),
                ("FACTORIX_BOOTSTRAP_TOKEN", "synthetic-app-secret-bootstrap-token"),
            ];
            let mut env = BTreeMap::new();
            env.insert("FX_PROJECT_NAME".into(), plan.project.clone());
            env.insert("FX_APP_SECRET_FILES".into(), "1".into());
            for (key, value) in secret_env {
                env.insert(key.into(), value.into());
            }
            let env_body: String = env.iter().map(|(k, v)| format!("{k}={v}\n")).collect();
            registry::write(&root.join("installation.env"), env_body.as_bytes())?;
            crate::provisioning::write_runtime_secret_files(&root, &env)?;
            let image_ids: BTreeMap<&str, String> = [
                ("app", format!("sha256:{}", "a".repeat(64))),
                ("postgres", format!("sha256:{}", "b".repeat(64))),
                ("rabbitmq", format!("sha256:{}", "c".repeat(64))),
                ("tdengine", format!("sha256:{}", "d".repeat(64))),
            ]
            .into_iter()
            .collect();
            let manifest_digests: BTreeMap<&str, String> = [
                ("app", format!("sha256:{}", "9".repeat(64))),
                ("postgres", format!("sha256:{}", "8".repeat(64))),
                ("rabbitmq", format!("sha256:{}", "7".repeat(64))),
                ("tdengine", format!("sha256:{}", "6".repeat(64))),
            ]
            .into_iter()
            .collect();
            let aliases = [
                ("app", "factorix/appliance:1.0.0-beta.1"),
                ("postgres", "factorix/postgres:17"),
                ("rabbitmq", "factorix/rabbitmq:4"),
                ("tdengine", "factorix/tdengine:3"),
            ];
            let mut images = BTreeMap::new();
            for (name, alias) in aliases {
                images.insert(
                    name.to_string(),
                    Image {
                        alias: alias.into(),
                        image_id: image_ids[name].clone(),
                        manifest_digest: Some(manifest_digests[name].clone()),
                    },
                );
            }
            let manifest = Manifest {
                schema_version: 2,
                version: version.into(),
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
                release_version: version.into(),
                state: "AWAITING_FIRST_RUN".into(),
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
            let mut containers = Vec::new();
            for (service, cid) in &container_ids {
                let mounts = match *service {
                    "postgres" => vec![json!({"Type":"volume","Name":format!("{}-pg-data", plan.project),"Destination":"/var/lib/postgresql/data","RW":true})],
                    "rabbitmq" => vec![json!({"Type":"volume","Name":format!("{}-rmq-data", plan.project),"Destination":"/var/lib/rabbitmq","RW":true})],
                    "tdengine" => vec![
                        json!({"Type":"volume","Name":format!("{}-td-data", plan.project),"Destination":"/var/lib/taos","RW":true}),
                        json!({"Type":"volume","Name":format!("{}-td-log", plan.project),"Destination":"/var/log/taos","RW":true}),
                    ],
                    "app" => {
                        let mut items = vec![json!({"Type":"volume","Name":format!("{}-app-data", plan.project),"Destination":"/data","RW":true})];
                        for (_, name) in crate::provisioning::RUNTIME_SECRET_FILES {
                            items.push(json!({
                                "Type":"bind",
                                "Source": root.join("runtime-secrets").join(name).to_string_lossy(),
                                "Destination": format!("/run/secrets/{name}"),
                                "RW": false
                            }));
                        }
                        items
                    }
                    _ => unreachable!(),
                };
                let ports = if *service == "app" {
                    json!({
                        "8080/tcp":[{"HostIp":plan.http_bind,"HostPort":plan.http_port.to_string()}],
                        "8443/tcp":[{"HostIp":plan.https_bind,"HostPort":plan.https_port.to_string()}]
                    })
                } else {
                    json!({})
                };
                let labels = json!({
                    "com.factorix.managed":"true",
                    "com.factorix.instance-id":plan.id.to_string(),
                    "com.factorix.provisioning-id":journal.operation_id.to_string(),
                    "com.factorix.release-version":version,
                    "com.docker.compose.service":service,
                });
                containers.push(MockContainer {
                    id: cid.clone(),
                    service: (*service).into(),
                    image_id: image_ids[service].clone(),
                    mounts: Value::Array(mounts),
                    ports,
                    labels,
                });
                journal
                    .owned_resources
                    .insert(format!("container:{service}"), cid.clone());
            }
            journal.save(&root)?;
            Ok(Self {
                _dir: dir,
                registry,
                id,
                root,
                installation,
                journal,
                containers,
            })
        }

        fn docker(&self) -> (Docker, Arc<ObserverDocker>) {
            self.docker_with_stop_state(None)
        }

        fn docker_with_stop_state(&self, stop_state: Option<Value>) -> (Docker, Arc<ObserverDocker>) {
            let mock = Arc::new(ObserverDocker {
                daemon_id: "fixture-daemon".into(),
                project: self.installation.plan.project.clone(),
                containers: self.containers.clone(),
                stop_state,
                calls: Mutex::new(Vec::new()),
            });
            let docker = Docker::with_mock("fixture-daemon", mock.clone());
            (docker, mock)
        }

        fn save_journal(&mut self) -> Result<()> {
            self.journal.save(&self.root)
        }

        fn container_id(&self, service: &str) -> &str {
            &self
                .containers
                .iter()
                .find(|container| container.service == service)
                .unwrap()
                .id
        }
    }

    #[test]
    fn manager_stop_checks_the_app_exit_before_recording_success() -> Result<()> {
        let state = json!({"Running":false,"Status":"exited","ExitCode":0,"OOMKilled":false});
        for (action, change, expected, stops) in [
            ("stop", json!({}), "STOPPED", 4),
            ("stop", json!({"ExitCode":1}), "RECOVERY_REQUIRED", 4),
            ("stop", json!({"ExitCode":137}), "RECOVERY_REQUIRED", 4),
            ("stop", json!({"OOMKilled":true}), "RECOVERY_REQUIRED", 4),
            ("stop", json!({"ExitCode":null}), "RECOVERY_REQUIRED", 4),
            ("stop", json!({"Running":true,"Status":"running"}), "RECOVERY_REQUIRED", 1),
            ("restart", json!({"ExitCode":1}), "RECOVERY_REQUIRED", 4),
        ] {
            let f = TestInstall::new()?;
            let mut observed = state.clone();
            for (key, val) in change.as_object().unwrap() {
                observed[key] = val.clone();
            }
            let (d, mock) = f.docker_with_stop_state(Some(observed));
            let result = manage(&d, &f.registry, f.id, action, None, None, false);
            if expected == "STOPPED" {
                assert_eq!(result?["state"], expected);
            } else {
                assert!(result.unwrap_err().to_string().contains("pending data"));
            }
            let saved: Installation = registry::read_json(&f.root.join("installation.json"))?;
            assert_eq!(saved.state, expected);
            let calls = mock.calls.lock().unwrap();
            assert_eq!(calls.iter().filter(|call| call[0] == "stop").count(), stops);
            assert_eq!(calls.iter().find(|call| call[0] == "stop").unwrap()[3], "4".repeat(64));
        }
        Ok(())
    }

    #[test]
    fn inventory_isolates_partial_directories_without_losing_valid_instances() -> Result<()> {
        let fixture = TestInstall::new()?;
        let partial = Uuid::new_v4();
        let malformed = Uuid::new_v4();
        fs::create_dir(fixture.registry.instance(partial))?;
        fs::create_dir(fixture.registry.instance(malformed))?;
        fs::write(fixture.registry.instance(malformed).join("installation.json"), b"{")?;
        let (healthy, unavailable) = fixture.registry.inventory()?;
        assert_eq!(healthy.len(), 1);
        assert_eq!(healthy[0].plan.id, fixture.id);
        assert_eq!(unavailable.len(), 2);
        assert!(unavailable.contains(&partial));
        assert!(unavailable.contains(&malformed));
        assert!(fixture.registry.update_index().is_err());
        assert!(fixture.registry.read(fixture.id).is_ok());
        assert!(fixture.registry.instance(partial).exists());
        Ok(())
    }

    #[test]
    fn wrong_recovery_media_preserves_installation_and_journal() -> Result<()> {
        let (_media, package) = verification::online_installer_tests::recovery_media()?;
        for (action, state) in [("repair", "COMPLETE"), ("resume", "FAILED")] {
            let mut fixture = TestInstall::new()?;
            let manifest_file = fixture.root.join("release-manifest.json");
            let mut manifest: Manifest = registry::read_json(&manifest_file)?;
            manifest.version = "1.0.0".into();
            manifest.alembic_head = "0030_outbox_dispatch".into();
            registry::write_json(&manifest_file, &manifest)?;
            fixture.installation.release_version = manifest.version;
            fixture.installation.manifest_sha256 = verification::hash(&manifest_file)?;
            let installation_file = fixture.root.join("installation.json");
            registry::write_json(&installation_file, &fixture.installation)?;
            fixture.journal.state = state.into();
            fixture.save_journal()?;

            let journal_file = fixture.root.join("journal.json");
            let before = (fs::read(&installation_file)?, fs::read(&journal_file)?);
            let (docker, mock) = fixture.docker();
            let error = manage(
                &docker,
                &fixture.registry,
                fixture.id,
                action,
                Some(&package),
                None,
                false,
            )
            .expect_err("new release media must not change an existing installation");
            assert!(error.to_string().contains("exact original release package"));
            assert_eq!(before, (fs::read(installation_file)?, fs::read(journal_file)?));
            assert!(mock.calls.lock().unwrap().iter().all(|call| call[0] == "info"));
        }
        Ok(())
    }

    #[test]
    fn baseline_returns_only_local_structural_observation() -> Result<()> {
        let fixture = TestInstall::new()?;
        let (d, mock) = fixture.docker();
        let out = inspect_update_baseline(&d, &fixture.registry, fixture.id)?;
        assert_eq!(out["schema_version"], 1);
        let instance = fixture.id.to_string();
        let provisioning_id = fixture.journal.operation_id.to_string();
        assert_eq!(out["instance"].as_str(), Some(instance.as_str()));
        assert_eq!(out["project"].as_str(), Some(fixture.installation.plan.project.as_str()));
        assert_eq!(out["provisioning_id"].as_str(), Some(provisioning_id.as_str()));
        assert_eq!(out["release_version"], "1.0.0-beta.1");
        assert_eq!(out["source_commit"], "0123456789abcdef0123456789abcdef01234567");
        assert_eq!(out["manifest_schema_head"], "0027_rbac_roles");
        for service in lifecycle::SERVICES {
            assert_eq!(out["services"][service]["container_id"], fixture.container_id(service));
            assert!(out["services"][service]["image_id"]
                .as_str()
                .is_some_and(|id| id.starts_with("sha256:")));
        }
        assert_eq!(out["publisher_authenticity_verified"], false);
        assert_eq!(out["schema_runtime_verified"], false);
        assert_eq!(out["apply_authorized"], false);
        let serialized = serde_json::to_string(&out)?;
        for forbidden in [
            "synthetic-app-secret",
            "FX_APP_SECRET_FILES",
            "FACTORIX_DATABASE_URL",
            "FACTORIX_BOOTSTRAP_TOKEN",
        ] {
            assert!(!serialized.contains(forbidden));
        }
        let calls = mock.calls.lock().unwrap().clone();
        assert!(!calls.is_empty());
        assert!(calls.iter().all(|call| matches!(
            call.first().map(String::as_str),
            Some("info" | "ps" | "container")
        )));
        assert!(calls.iter().flatten().all(|arg| !arg.contains("synthetic-app-secret")));
        Ok(())
    }

    fn assert_rejected_before_docker(fixture: &TestInstall, expected: &str) -> Result<()> {
        let (d, mock) = fixture.docker();
        let error = inspect_update_baseline(&d, &fixture.registry, fixture.id)
            .expect_err("fixture must be rejected before Docker inspection");
        assert!(format!("{error:#}").contains(expected), "unexpected error {error:#}");
        let calls = mock.calls.lock().unwrap().clone();
        assert!(calls.is_empty(), "Docker was called before rejection: {calls:?}");
        Ok(())
    }

    #[test]
    fn baseline_rejects_incomplete_uninstall_provisional_and_ownerless_before_observer() -> Result<()> {
        let mut fixture = TestInstall::new()?;
        fixture.journal.state = "IN_PROGRESS".into();
        fixture.save_journal()?;
        assert_rejected_before_docker(&fixture, "completed install")?;

        fixture.journal.state = "COMPLETE".into();
        fixture.journal.kind = "uninstall-keep".into();
        fixture.save_journal()?;
        assert_rejected_before_docker(&fixture, "completed install")?;

        fixture.journal.kind = "install".into();
        fixture.journal.intended_resources.insert("compose-up".into(), "intent".into());
        fixture.save_journal()?;
        assert_rejected_before_docker(&fixture, "completed install")?;

        fixture.journal.intended_resources.clear();
        fixture.journal.owned_resources.remove("container:app");
        fixture.save_journal()?;
        assert_rejected_before_docker(&fixture, "no recorded container identity")?;
        Ok(())
    }

    #[test]
    fn baseline_rejects_tampered_manifest_before_observer() -> Result<()> {
        let fixture = TestInstall::new()?;
        registry::write(&fixture.root.join("release-manifest.json"), b"{}\n")?;
        assert_rejected_before_docker(&fixture, "Managed configuration changed")?;
        Ok(())
    }

    #[test]
    fn baseline_rejects_unknown_instance_before_observer() -> Result<()> {
        let fixture = TestInstall::new()?;
        let (d, mock) = fixture.docker();
        let missing = Uuid::from_u128(999);
        assert!(inspect_update_baseline(&d, &fixture.registry, missing).is_err());
        assert!(mock.calls.lock().unwrap().is_empty());
        Ok(())
    }

    #[test]
    fn baseline_rejects_bad_image_changed_identity_and_foreign_labels() -> Result<()> {
        let mut bad_image = TestInstall::new()?;
        bad_image
            .containers
            .iter_mut()
            .find(|container| container.service == "rabbitmq")
            .unwrap()
            .image_id = format!("sha256:{}", "f".repeat(64));
        let (d, mock) = bad_image.docker();
        let error = inspect_update_baseline(&d, &bad_image.registry, bad_image.id)
            .expect_err("bad image must fail");
        assert!(format!("{error:#}").contains("image differs"));
        assert!(!mock.calls.lock().unwrap().is_empty());

        let mut changed_id = TestInstall::new()?;
        changed_id
            .journal
            .owned_resources
            .insert("container:app".into(), "9".repeat(64));
        changed_id.save_journal()?;
        let (d, _mock) = changed_id.docker();
        assert!(inspect_update_baseline(&d, &changed_id.registry, changed_id.id).is_err());

        let mut foreign = TestInstall::new()?;
        foreign.containers[0].labels["com.factorix.instance-id"] = json!("foreign-instance");
        let (d, _mock) = foreign.docker();
        assert!(inspect_update_baseline(&d, &foreign.registry, foreign.id).is_err());
        Ok(())
    }

    fn matching_source(fixture: &TestInstall) -> VerifiedInstallationSource {
        let manifest: Manifest = registry::read_json(&fixture.root.join("release-manifest.json")).unwrap();
        let app = manifest.images.get("app").unwrap();
        VerifiedInstallationSource {
            version: manifest.version.clone(),
            source_commit: manifest.source_commit.clone(),
            local_image_reference: app.alias.clone(),
            local_manifest_digest: app.manifest_digest.clone().unwrap(),
            local_config_identity: app.image_id.clone(),
            root_source: "synthetic_test",
            artifact_name: "synthetic-media.zip".into(),
            artifact_length: 1,
            package_provenance: crate::release_channel::PackageProvenance {
                schema_version: 1,
                artifact_sha256: "0".repeat(64),
                release_metadata_sha256: "1".repeat(64),
                manifest_sha256: fixture.installation.manifest_sha256.clone(),
                package_fingerprint: fixture.installation.plan.package_sha256.clone(),
                compose_sha256: fixture.installation.compose_sha256.clone(),
            },
        }
    }

    #[test]
    fn signed_source_match_is_read_only_and_never_grants_publisher_or_apply_authority() -> Result<()> {
        let fixture = TestInstall::new()?;
        let source = matching_source(&fixture);
        let install_before = fs::read(fixture.root.join("installation.json"))?;
        let journal_before = fs::read(fixture.root.join("journal.json"))?;
        let (d, mock) = fixture.docker();
        let out = verify_installed_source(&d, &fixture.registry, fixture.id, &source)?;
        assert_eq!(out["signed_source_match"]["status"], "match");
        assert_eq!(out["signed_source_match"]["release_version"], "1.0.0-beta.1");
        assert_eq!(
            out["signed_source_match"]["source_commit"],
            "0123456789abcdef0123456789abcdef01234567"
        );
        assert_eq!(out["signed_source_match"]["signed_artifact_sha256"], "0".repeat(64));
        assert_eq!(out["signed_source_match"]["original_zip_reverified"], false);
        assert_eq!(out["signed_source_match"]["installed_state_freshness_verified"], false);
        assert_eq!(out["publisher_authenticity_verified"], false);
        assert_eq!(out["schema_runtime_verified"], false);
        assert_eq!(out["apply_authorized"], false);
        assert_eq!(fs::read(fixture.root.join("installation.json"))?, install_before);
        assert_eq!(fs::read(fixture.root.join("journal.json"))?, journal_before);
        let calls = mock.calls.lock().unwrap().clone();
        assert!(!calls.is_empty());
        assert!(calls.iter().all(|call| matches!(
            call.first().map(String::as_str),
            Some("info" | "ps" | "container")
        )));
        let serialized = serde_json::to_string(&out)?;
        for forbidden in [
            "synthetic-app-secret",
            "FX_APP_SECRET_FILES",
            "FACTORIX_DATABASE_URL",
            "FACTORIX_BOOTSTRAP_TOKEN",
        ] {
            assert!(!serialized.contains(forbidden));
        }
        Ok(())
    }

    #[test]
    fn signed_source_match_rejects_each_version_hash_and_image_mismatch() -> Result<()> {
        let fixture = TestInstall::new()?;
        let base = matching_source(&fixture);
        let mut cases: Vec<(&str, VerifiedInstallationSource, &str)> = Vec::new();
        let mut changed = base.clone();
        changed.version = "1.0.0-beta.2".into();
        cases.push(("version", changed, "release version does not match"));
        changed = base.clone();
        changed.source_commit = "f".repeat(40);
        cases.push(("commit", changed, "source commit does not match"));
        changed = base.clone();
        changed.package_provenance.manifest_sha256 = "0".repeat(64);
        cases.push(("manifest-hash", changed, "manifest hash does not match"));
        changed = base.clone();
        changed.package_provenance.compose_sha256 = "0".repeat(64);
        cases.push(("compose-hash", changed, "Compose hash does not match"));
        changed = base.clone();
        changed.package_provenance.package_fingerprint = "0".repeat(64);
        cases.push(("fingerprint", changed, "package fingerprint does not match"));
        changed = base.clone();
        changed.local_image_reference = "factorix/appliance:other".into();
        cases.push(("alias", changed, "image alias does not match"));
        changed = base.clone();
        changed.local_config_identity = format!("sha256:{}", "0".repeat(64));
        cases.push(("config", changed, "config identity does not match"));
        changed = base.clone();
        changed.local_manifest_digest = format!("sha256:{}", "0".repeat(64));
        cases.push(("manifest-digest", changed, "manifest digest does not match"));
        for (name, source, expected) in cases {
            let (d, _) = fixture.docker();
            let error = verify_installed_source(&d, &fixture.registry, fixture.id, &source)
                .expect_err("mismatched signed source must be rejected");
            assert!(format!("{error:#}").contains(expected), "{name}: {error:#}");
        }
        Ok(())
    }

    #[test]
    fn signed_source_match_rejects_legacy_schema1_installation() -> Result<()> {
        let mut fixture = TestInstall::new()?;
        let source = matching_source(&fixture);
        let manifest_path = fixture.root.join("release-manifest.json");
        let mut manifest: Manifest = registry::read_json(&manifest_path)?;
        manifest.schema_version = 1;
        for image in manifest.images.values_mut() {
            image.manifest_digest = None;
        }
        registry::write_json(&manifest_path, &manifest)?;
        fixture.installation.manifest_sha256 = verification::hash(&manifest_path)?;
        registry::write_json(&fixture.root.join("installation.json"), &fixture.installation)?;
        let (d, _) = fixture.docker();
        let error = verify_installed_source(&d, &fixture.registry, fixture.id, &source)
            .expect_err("legacy schema 1 must not match an online signed source");
        assert!(
            format!("{error:#}").contains("online-dependency installation (schema 2)"),
            "{error:#}"
        );
        Ok(())
    }
}
