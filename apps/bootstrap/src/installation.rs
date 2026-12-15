use crate::{
    configuration::Plan,
    docker::Docker,
    host,
    journal::Journal,
    lifecycle, preflight, provisioning,
    registry::{self, Installation, Registry},
    verification::{self, Package},
};
use anyhow::{Context, ensure, Result};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    fs,
    path::Path,
    sync::{Mutex, OnceLock},
};
use uuid::Uuid;

static CANCELLED: OnceLock<Mutex<BTreeSet<Uuid>>> = OnceLock::new();
fn cancellations() -> &'static Mutex<BTreeSet<Uuid>> {
    CANCELLED.get_or_init(|| Mutex::new(BTreeSet::new()))
}

pub fn request_cancel(id: Uuid) -> Result<()> {
    cancellations()
        .lock()
        .map_err(|_| anyhow::anyhow!("Cancellation state unavailable"))?
        .insert(id);
    Ok(())
}
pub fn cancel_boundary(root: &Path, j: &mut Journal) -> Result<()> {
    if cancellations()
        .lock()
        .map_err(|_| anyhow::anyhow!("Cancellation state unavailable"))?
        .remove(&j.deployment_id)
    {
        j.state = "CANCELLED".into();
        j.stage(root, "CancelledAtSafeBoundary")?;
        anyhow::bail!("Installation cancelled at a safe boundary; resume with the same package or remove its owned resources");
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
    let result = (|| {
        let m = lifecycle::manifest(root, i)?;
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
    finish(root, i, j, result)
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

pub fn instance_view(i: &Installation) -> Value {
    json!({"instance":i.plan.id,"id":i.plan.id,"label":i.plan.settings.label,"state":i.state,"version":i.release_version,"url":i.plan.url,"project":i.plan.project,"http_port":i.plan.http_port,"https_port":i.plan.https_port})
}

pub fn setup_code(d: &Docker, r: &Registry, id: Uuid) -> Result<String> {
    let (i, j) = current(d, r, id)?;
    let root = r.instance(id);
    ensure!(
        lifecycle::verify(d, &root, &i, &j)?["state"] == "AWAITING_FIRST_RUN",
        "Setup code is available only during first-run handoff"
    );
    let env = fs::read_to_string(root.join("installation.env"))?;
    Ok(env
        .lines()
        .find_map(|l| l.strip_prefix("FACTORIX_BOOTSTRAP_TOKEN="))
        .filter(|s| !s.is_empty())
        .ok_or_else(|| anyhow::anyhow!("Setup code is missing"))?
        .to_string())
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
                o["daemon_usage"] = json!(d.text(&["system", "df", "--format", "{{json .}}"])?);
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
    (i, j) = current(d, r, id)?;
    d.check_identity()?;
    ensure!(
        !j.kind.starts_with("uninstall-") || j.state == "COMPLETE" || action == "uninstall",
        "An uninstall is incomplete; resume the same uninstall mode"
    );
    match action {
        "stop" => {
            lifecycle::stop(d, &i, &j)?;
            i.state = "STOPPED".into();
            registry::write_json(&root.join("installation.json"), &i)?;
            Ok(instance_view(&i))
        }
        "start" | "restart" | "repair" | "resume" => {
            if action == "restart" {
                lifecycle::stop(d, &i, &j)?;
            }
            let fresh = action == "resume" && j.kind == "install" && j.state != "COMPLETE";
            j.state = "IN_PROGRESS".into();
            j.save(&root)?;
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
