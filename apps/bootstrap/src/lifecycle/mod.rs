use crate::{
    docker::Docker,
    journal::Journal,
    registry::{self, Installation, Registry},
    verification::{self, Manifest},
};
use anyhow::{anyhow, ensure, Context, Result};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsString,
    fs,
    path::Path,
};
use uuid::Uuid;

pub const VOLUMES: [&str; 5] = ["pg-data", "rmq-data", "td-data", "td-log", "app-data"];
pub const SERVICES: [&str; 4] = ["app", "tdengine", "rabbitmq", "postgres"];

/// Whether a start may run managed database provisioning/migration maintenance.
///
/// Provisioning rewrites managed role credentials and migration/post-grant maintenance mutates
/// the schema. Both are reserved for a freshly confirmed installation (or the durable resume of
/// that exact incomplete install operation). Regular start/restart/exact repair must only verify
/// the runtime schema and fail closed when a migration is required.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DatabaseBootstrap {
    FreshInstall,
    VerifyOnly,
}

const POST_DATABASE_BOOTSTRAP_STAGES: [&str; 4] = [
    "StartingApplication",
    "InfrastructureVerification",
    "AwaitingFirstRun",
    "FinalVerification",
];

fn managed_database_bootstrap_allowed(bootstrap: DatabaseBootstrap, j: &Journal) -> bool {
    bootstrap == DatabaseBootstrap::FreshInstall
        && j.kind == "install"
        && j.state == "IN_PROGRESS"
        // A failed app start can be retried without replaying successful database maintenance.
        && !j.completed_steps.iter().any(|step| step == "VerifyingDatabaseRuntime")
        && !POST_DATABASE_BOOTSTRAP_STAGES.iter().any(|stage| {
            j.stage == *stage || j.completed_steps.iter().any(|step| step == stage)
        })
}

pub fn manifest(root: &Path, i: &Installation) -> Result<Manifest> {
    for (name, hash) in [
        ("compose.yaml", &i.compose_sha256),
        ("installation.env", &i.env_sha256),
        ("release-manifest.json", &i.manifest_sha256),
    ] {
        let p = root.join(name);
        registry::no_links(&p)?;
        ensure!(
            verification::hash(&p)? == *hash,
            "Managed configuration changed; investigate before proceeding"
        );
    }
    let env = verification::deployment_env(root)?;
    crate::provisioning::verify_runtime_secret_files(root, &env)?;
    registry::read_json(&root.join("release-manifest.json"))
}
fn names(d: &Docker, kind: &str) -> Result<BTreeSet<String>> {
    Ok(d.text(&[kind, "ls", "--format", "{{.Name}}"])?
        .trim()
        .lines()
        .map(str::to_owned)
        .collect())
}
fn object(d: &Docker, kind: &str, name: &str) -> Result<Option<Value>> {
    if !names(d, kind)?.contains(name) {
        return Ok(None);
    }
    Ok(Some(d.json(&[
        kind,
        "inspect",
        "--format",
        "{{json .}}",
        name,
    ])?))
}
fn object_identity(v: &Value, kind: &str) -> Result<String> {
    let key = if kind == "network" { "Id" } else { "CreatedAt" };
    v[key]
        .as_str()
        .filter(|x| !x.is_empty())
        .map(str::to_owned)
        .ok_or_else(|| anyhow!("Docker object returned no stable identity"))
}
fn labels(v: &Value, i: &Installation) -> bool {
    v["Labels"]["com.factorix.managed"] == "true"
        && v["Labels"]["com.factorix.instance-id"] == i.plan.id.to_string()
}
fn check_owned(v: &Value, i: &Installation, j: &Journal, kind: &str, name: &str) -> Result<()> {
    ensure!(labels(v, i), "Preserving unowned Docker {kind} {name}");
    let id = object_identity(v, kind)?;
    ensure!(
        j.owned_resources.get(name) == Some(&id),
        "Preserving Docker {kind} {name}: recorded identity differs"
    );
    Ok(())
}
fn write_inventory(root: &Path, j: &Journal) -> Result<()> {
    registry::write_json(
        &root.join("resource-inventory.json"),
        &json!({"schema_version":1,"deployment_id":j.deployment_id,"daemon_id":j.daemon_id,"owned":j.owned_resources}),
    )
}

pub fn provision(
    d: &Docker,
    root: &Path,
    i: &Installation,
    j: &mut Journal,
    allow_new_volumes: bool,
) -> Result<()> {
    for (kind, suffix) in VOLUMES
        .iter()
        .map(|x| ("volume", *x))
        .chain(std::iter::once(("network", "net")))
    {
        crate::installation::cancel_boundary(root, j)?;
        let name = format!("{}-{suffix}", i.plan.project);
        if let Some(actual) = object(d, kind, &name)? {
            if !j.owned_resources.contains_key(&name) {
                ensure!(
                    labels(&actual, i)
                        && actual["Labels"]["com.factorix.intent"].as_str()
                            == j.intended_resources.get(&name).map(String::as_str)
                        && j.intended_resources.contains_key(&name),
                    "Unowned {kind} name collision at {name}"
                );
                j.owned_resources
                    .insert(name.clone(), object_identity(&actual, kind)?);
                j.save(root)?;
            }
            check_owned(&actual, i, j, kind, &name)?;
            if kind == "network" {
                ensure!(
                    actual["IPAM"]["Config"][0]["Subnet"] == i.plan.subnet.to_string(),
                    "Actual network subnet differs from recorded plan"
                );
            }
            continue;
        }
        ensure!(
            kind != "volume" || (allow_new_volumes && !j.owned_resources.contains_key(&name)),
            "An existing data volume is absent; refusing to create an empty replacement"
        );
        if kind == "network" {
            let confirmed = i.plan.subnet.to_string();
            ensure!(crate::network::allocate(d, Some(&confirmed))? == i.plan.subnet,
                "Recorded subnet conflicts with current routing; refusing to change it silently");
        }
        let intent = Uuid::new_v4().to_string();
        j.intended_resources.insert(name.clone(), intent.clone());
        j.save(root)?;
        d.check_identity()?;
        let instance = format!("com.factorix.instance-id={}", i.plan.id);
        let operation = format!("com.factorix.intent={intent}");
        let resource = format!("com.factorix.resource-type={suffix}");
        let subnet = i.plan.subnet.to_string();
        let mut args = vec![
            kind,
            "create",
            "--driver",
            if kind == "network" { "bridge" } else { "local" },
            "--label",
            "com.factorix.managed=true",
            "--label",
            &instance,
            "--label",
            &operation,
            "--label",
            &resource,
        ];
        if kind == "network" {
            args.extend(["--subnet", &subnet]);
        }
        args.push(&name);
        d.run(&args, None, 30)?;
        let actual = object(d, kind, &name)?
            .ok_or_else(|| anyhow!("Created Docker {kind} is not visible"))?;
        ensure!(
            labels(&actual, i) && actual["Labels"]["com.factorix.intent"] == intent,
            "Created object did not prove ownership"
        );
        j.owned_resources
            .insert(name, object_identity(&actual, kind)?);
        j.save(root)?;
    }
    write_inventory(root, j)
}

fn project_containers_inner(
    d: &Docker,
    i: &Installation,
    j: &Journal,
    allowed_data_versions: Option<&BTreeSet<String>>,
) -> Result<BTreeMap<String, String>> {
    let p = &i.plan.project;
    let all = d.text(&[
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        &format!("label=com.docker.compose.project={p}"),
    ])?;
    let mut ids = BTreeMap::new();
    for id in all.lines() {
        let v = d.json(&[
            "container",
            "inspect",
            "--format",
            "{{json .Config.Labels}}",
            id,
        ])?;
        let svc = v["com.docker.compose.service"].as_str().unwrap_or("");
        let known = j.owned_resources.get(&format!("container:{svc}"));
        let label_version = v["com.factorix.release-version"]
            .as_str()
            .unwrap_or("");
        let version_ok = if svc == "app" {
            label_version == i.release_version
        } else if let Some(allowed) = allowed_data_versions {
            allowed.contains(label_version)
        } else {
            crate::verification::valid_release_version_label(label_version)
        };
        ensure!(
            v["com.factorix.managed"] == "true"
                && v["com.factorix.instance-id"] == i.plan.id.to_string()
                && v["com.factorix.provisioning-id"] == j.operation_id.to_string()
                && version_ok
                && SERVICES.contains(&svc)
                && ids.insert(svc.to_string(), id.to_string()).is_none(),
            "Unrecognized container in project; no destructive action taken"
        );
        ensure!(
            known.map_or(j.intended_resources.contains_key("compose-up"), |x| x == id),
            "Container identity changed; investigate rather than overwrite"
        );
    }
    Ok(ids)
}

pub fn project_containers(
    d: &Docker,
    i: &Installation,
    j: &Journal,
) -> Result<BTreeMap<String, String>> {
    project_containers_inner(d, i, j, None)
}

pub(crate) fn project_containers_for_root(
    root: &Path,
    d: &Docker,
    i: &Installation,
    j: &Journal,
) -> Result<BTreeMap<String, String>> {
    let allowed = crate::verification::allowed_data_release_versions(root, &i.release_version)?;
    project_containers_inner(d, i, j, Some(&allowed))
}

pub fn assert_images(d: &Docker, m: &Manifest) -> Result<()> {
    for image in m.images.values() {
        ensure!(
            d.image_id(&image.alias)?.as_deref().is_some_and(|id| image.matches_engine_id(id)),
            "Missing or different image alias {}; supply the original release package",
            image.alias
        );
    }
    Ok(())
}
fn deployment_env_path(root: &Path) -> Result<String> {
    root.join("installation.env")
        .to_str()
        .map(str::to_owned)
        .ok_or_else(|| anyhow!("Deployment environment path is not UTF-8"))
}

const PROVISION_MAINTENANCE_ENV_KEYS: &[&str] = &[
    "POSTGRES_USER",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "POSTGRES_APP_PASSWORD",
    "POSTGRES_MIGRATOR_PASSWORD",
];
const MIGRATION_MAINTENANCE_ENV_KEYS: &[&str] = &[
    "FACTORIX_MIGRATION_DATABASE_URL",
    "POSTGRES_DB",
];

fn projected_maintenance_env(env: &BTreeMap<String, String>, keys: &[&str]) -> Result<String> {
    let mut body = String::new();
    for key in keys {
        let value = env
            .get(*key)
            .filter(|value| !value.is_empty())
            .ok_or_else(|| anyhow!("Missing required maintenance environment key {key}"))?;
        ensure!(
            value.bytes().all(|byte| byte.is_ascii_graphic()),
            "Maintenance environment value for {key} contains whitespace or control characters"
        );
        body.push_str(key);
        body.push('=');
        body.push_str(value);
        body.push('\n');
    }
    Ok(body)
}

fn write_maintenance_env(root: &Path, body: &str) -> Result<tempfile::TempPath> {
    registry::no_links(root)?;
    let mut file = tempfile::Builder::new()
        .prefix(".factorix-maintenance-")
        .tempfile_in(root)
        .context("Could not create transient maintenance environment file")?;
    {
        use std::io::Write;
        file.write_all(body.as_bytes())?;
        file.flush()?;
        file.as_file().sync_all()?;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(file.path(), std::fs::Permissions::from_mode(0o600))?;
    }
    let path = file.into_temp_path();
    registry::no_links(&path)?;
    let meta = std::fs::symlink_metadata(&path)?;
    ensure!(
        meta.file_type().is_file() && !meta.file_type().is_symlink(),
        "Transient maintenance environment path is not a regular file"
    );
    Ok(path)
}

/// Markerless legacy installs retain the original Compose one-shot wire file custody.
fn compose_run_one_shot(
    d: &Docker,
    root: &Path,
    project: &str,
    extra: &[&str],
    seconds: u64,
) -> Result<()> {
    let env_path = deployment_env_path(root)?;
    let mut args = vec![
        "run",
        "--rm",
        "--no-deps",
        "--pull",
        "never",
        "--env-from-file",
        env_path.as_str(),
    ];
    args.extend_from_slice(extra);
    d.compose(root, project, &args, seconds).map(|_| ())
}

fn maintenance_job_name(i: &Installation, kind: &str) -> String {
    format!("{}-maint-{}", i.plan.project, kind)
}

fn maintenance_labels(i: &Installation, j: &Journal, kind: &str) -> Vec<(&'static str, String)> {
    vec![
        ("com.factorix.managed", "true".into()),
        ("com.factorix.instance-id", i.plan.id.to_string()),
        ("com.factorix.provisioning-id", j.deployment_id.to_string()),
        ("com.factorix.operation-id", j.operation_id.to_string()),
        ("com.factorix.resource-type", "maintenance".into()),
        ("com.factorix.maintenance-kind", kind.into()),
    ]
}

fn reconcile_maintenance_jobs(
    d: &Docker,
    i: &Installation,
    j: &Journal,
    image_id: &str,
    network_id: &str,
    network_name: &str,
) -> Result<()> {
    let listed = d.text(&["ps", "-a", "--format", "{{.Names}}"])?;
    for kind in ["provision", "migrate", "verify"] {
        let candidate = maintenance_job_name(i, kind);
        if !listed.lines().any(|line| line == candidate) {
            continue;
        }
        let observed = d.json(&["inspect", "--format", "{{json .}}", &candidate])?;
        ensure!(
            observed["Name"] == format!("/{candidate}"),
            "Refusing to reconcile a maintenance container whose inspected name differs"
        );
        let observed_labels = &observed["Config"]["Labels"];
        for (key, value) in maintenance_labels(i, j, kind) {
            ensure!(
                observed_labels[key] == value.as_str(),
                "Refusing to reconcile an unowned or different-operation maintenance container"
            );
        }
        ensure!(
            observed["Image"] == image_id && observed["Config"]["Image"] == image_id,
            "Previous maintenance container image differs from the pinned release image; preserving it"
        );
        ensure!(
            observed["Config"]["Entrypoint"] == json!(["/usr/local/bin/python"])
                && observed["Config"]["Cmd"] == match kind {
                    "verify" => json!(VERIFY_COMMAND),
                    _ => json!([
                        "/opt/factorix/infrastructure/docker/provision_managed_db.py",
                        if kind == "migrate" { "migrate-managed" } else { "provision" },
                    ]),
                }
                && observed["HostConfig"]["ReadonlyRootfs"] == true
                && matches!(observed["HostConfig"]["NetworkMode"].as_str(), Some(mode) if mode == network_id || mode == network_name)
                && observed["NetworkSettings"]["Networks"].as_object().is_some_and(|networks| {
                    networks.len() == 1 && networks.get(network_name).is_some_and(|endpoint| endpoint["NetworkID"] == network_id)
                }),
            "Previous maintenance container configuration differs from the isolated job contract; preserving it"
        );
        ensure!(
            observed["State"]["Running"] == false,
            "Previous managed database maintenance job is still running; reconcile it before retrying"
        );
        ensure!(
            matches!(observed["State"]["Status"].as_str(), Some("created" | "exited")),
            "Previous managed database maintenance container has an unexpected state; preserving it"
        );
        let id = observed["Id"]
            .as_str()
            .filter(|id| id.len() == 64 && id.chars().all(|c| c.is_ascii_hexdigit()))
            .ok_or_else(|| anyhow!("Previous maintenance container has no full immutable identity"))?;
        d.check_identity()?;
        d.run(&["rm", id], None, 30)?;
    }
    Ok(())
}

fn owned_network(d: &Docker, i: &Installation, j: &Journal) -> Result<(String, Value)> {
    let network_name = format!("{}-net", i.plan.project);
    let network = object(d, "network", &network_name)?
        .ok_or_else(|| anyhow!("Managed application network is missing; refusing maintenance container"))?;
    check_owned(&network, i, j, "network", &network_name)?;
    let id = object_identity(&network, "network")?;
    Ok((id, network))
}

fn has_alias(endpoint: &Value, alias: &str) -> bool {
    ["Aliases", "DNSNames"].iter().any(|field| {
        endpoint[*field]
            .as_array()
            .is_some_and(|items| items.iter().any(|item| item.as_str() == Some(alias)))
    })
}

fn validate_project_postgres_target(
    network_id: &str,
    network_name: &str,
    project_ids: &BTreeMap<String, String>,
    postgres: &Value,
    network_info: &Value,
    pg_image: &verification::Image,
    other_endpoints: &[(String, Value)],
    site: Option<&crate::docker::SiteBridge>,
) -> Result<()> {
    let pg_id = project_ids
        .get("postgres")
        .ok_or_else(|| anyhow!("Managed PostgreSQL container identity is missing; refusing maintenance container"))?;
    ensure!(
        postgres["Id"] == pg_id.as_str() && postgres["State"]["Running"] == true
            && postgres["State"]["Health"]["Status"] == "healthy"
            && postgres["Image"].as_str().is_some_and(|id| pg_image.matches_engine_id(id)),
        "Managed PostgreSQL container is not the healthy pinned project target; refusing maintenance container"
    );
    ensure!(
        matches!(postgres["HostConfig"]["NetworkMode"].as_str(), Some(mode) if mode == network_id || mode == network_name),
        "Managed PostgreSQL is not attached via the recorded application network"
    );
    let networks = postgres["NetworkSettings"]["Networks"]
        .as_object()
        .ok_or_else(|| anyhow!("Managed PostgreSQL network state is unavailable"))?;
    ensure!(
        networks.len() == 1 && networks.contains_key(network_name),
        "Managed PostgreSQL is attached to an unexpected network"
    );
    let pg_endpoint = &networks[network_name];
    ensure!(
        pg_endpoint["NetworkID"] == network_id && has_alias(pg_endpoint, "postgres"),
        "Managed PostgreSQL endpoint identity or service alias does not match"
    );
    let connected = network_info["Containers"]
        .as_object()
        .ok_or_else(|| anyhow!("Managed application network endpoint list is unavailable"))?;
    // Docker keeps a stopped app in ps -a, but detaches its endpoints until start.
    // Only that exact, previously identified container may be absent during restart.
    let detached_app = project_ids.get("app").filter(|id| {
        !connected.contains_key(*id) && other_endpoints.iter().any(|(cid, info)| {
            cid == *id && info["Id"] == cid.as_str()
                && info["State"]["Running"] == false && info["State"]["Status"] == "exited"
        })
    });
    let expected: BTreeSet<&str> = project_ids.values()
        .filter(|id| Some(*id) != detached_app)
        .map(String::as_str).collect();
    ensure!(
        connected.keys().all(|id| expected.contains(id.as_str()))
            && expected.iter().all(|id| connected.contains_key(*id)),
        "Managed application network has an unexpected endpoint; refusing maintenance container"
    );
    for (service, _) in project_ids {
        if service == "postgres" {
            continue;
        }
        let other = other_endpoints
            .iter()
            .find(|(id, _)| id == project_ids.get(service).unwrap())
            .map(|(_, value)| value)
            .ok_or_else(|| anyhow!("Managed project container inspection is unavailable"))?;
        ensure!(
            other["Id"] == project_ids.get(service).unwrap().as_str(),
            "Managed project container inspection identity does not match"
        );
        let other_nets = other["NetworkSettings"]["Networks"]
            .as_object()
            .ok_or_else(|| anyhow!("Managed project network state is unavailable"))?;
        let bridge = site.filter(|_| service == "app");
        let detached = service == "app" && detached_app.is_some();
        let matches_id = |endpoint: &Value, id: &str| {
            endpoint["NetworkID"] == id || (detached && endpoint["NetworkID"] == "")
        };
        if let Some(bridge) = bridge {
            let endpoint = other_nets.get(&bridge.name).context("Application site bridge missing")?;
            ensure!(matches_id(endpoint, &bridge.id) && has_alias(endpoint, &bridge.alias),
                "Application site bridge identity or alias changed");
        }
        ensure!(
            other_nets.len() == 1 + usize::from(bridge.is_some())
                && other_nets.get(network_name).is_some_and(|endpoint| {
                    matches_id(endpoint, network_id) && !has_alias(endpoint, "postgres")
                }),
            "Another project endpoint can resolve as PostgreSQL or uses an unexpected network"
        );
    }
    Ok(())
}

fn verify_project_postgres_target(
    d: &Docker,
    root: &Path,
    i: &Installation,
    j: &Journal,
    m: &Manifest,
    network_id: &str,
    network_name: &str,
    network_info: &Value,
) -> Result<()> {
    let ids = project_containers_for_root(root, d, i, j)?;
    let pg_id = ids
        .get("postgres")
        .ok_or_else(|| anyhow!("Managed PostgreSQL container identity is missing; refusing maintenance container"))?;
    let pg_image = m
        .images
        .get("postgres")
        .ok_or_else(|| anyhow!("Release manifest has no PostgreSQL image identity"))?;
    let postgres = d.json(&["inspect", "--format", "{{json .}}", pg_id])?;
    let mut others = Vec::new();
    for (service, id) in &ids {
        if service != "postgres" {
            others.push((id.clone(), d.json(&["inspect", "--format", "{{json .}}", id])?));
        }
    }
    validate_project_postgres_target(
        network_id, network_name, &ids, &postgres, network_info, pg_image, &others,
        d.site_bridge(root, &i.plan.project)?.as_ref(),
    )
}

/// Isolated packaged maintenance job: no runtime secret mounts, no durable/anonymous app-data
/// mount, no published ports or capabilities, exact owned network and pinned app image only.
#[allow(clippy::too_many_arguments)]
fn run_packaged_maintenance_job(
    d: &Docker,
    root: &Path,
    i: &Installation,
    j: &Journal,
    kind: &str,
    env_keys: &[&str],
    fixed_env: &[(&str, &str)],
    command: &[&str],
    seconds: u64,
) -> Result<()> {
    let deployment_env = verification::deployment_env(root)?;
    ensure!(
        crate::provisioning::app_secret_files_enabled(&deployment_env)?,
        "Packaged maintenance isolation requires recorded file-secret custody"
    );
    let m = manifest(root, i)?;
    let app_image = m
        .images
        .get("app")
        .ok_or_else(|| anyhow!("Release manifest has no application image identity"))?;
    d.check_identity()?;
    let image_id = d
        .image_id(&app_image.alias)?
        .filter(|id| app_image.matches_engine_id(id))
        .ok_or_else(|| anyhow!("Pinned application image is not available for managed database maintenance"))?;
    let network_name = format!("{}-net", i.plan.project);
    let (network_id, _) = owned_network(d, i, j)?;
    let name = maintenance_job_name(i, kind);
    reconcile_maintenance_jobs(d, i, j, &image_id, &network_id, &network_name)?;
    let (_, network_info) = owned_network(d, i, j)?;
    verify_project_postgres_target(d, root, i, j, &m, &network_id, &network_name, &network_info)?;
    let mut args: Vec<OsString> = vec![
        "run".into(), "--rm".into(), "--name".into(), name.clone().into(),
        "--pull".into(), "never".into(),
        "--network".into(), network_id.into(),
        "--read-only".into(),
        "--user".into(), "65534:65534".into(),
        "--cap-drop".into(), "ALL".into(),
        "--security-opt".into(), "no-new-privileges".into(),
        "--tmpfs".into(), "/tmp:rw,noexec,nosuid,size=16m,mode=1777".into(),
        "--tmpfs".into(), "/data:rw,noexec,nosuid,size=16m,mode=1777".into(),
        "-e".into(), "PYTHONDONTWRITEBYTECODE=1".into(),
        "-e".into(), "HOME=/tmp".into(),
    ];
    for (key, value) in maintenance_labels(i, j, kind) {
        args.push("--label".into());
        args.push(format!("{key}={value}").into());
    }
    for (key, value) in fixed_env {
        args.push("-e".into());
        args.push(format!("{key}={value}").into());
    }
    // Only the read-only verifier consumes a runtime URL. Keep it out of
    // the container configuration, mounts, process arguments and logs.
    let projected;
    let input = if kind == "verify" {
        ensure!(env_keys.is_empty() && command == VERIFY_COMMAND, "Unexpected verification contract");
        let url = deployment_env.get("FACTORIX_DATABASE_URL").ok_or_else(|| anyhow!("Missing database URL"))?;
        ensure!(!url.is_empty() && url.len() <= 4096 && url.bytes().all(|b| b.is_ascii_graphic()),
                "Invalid runtime database URL");
        args.push("--interactive".into());
        Some(url.as_bytes())
    } else {
        projected = write_maintenance_env(root, &projected_maintenance_env(&deployment_env, env_keys)?)?;
        args.push("--env-file".into());
        args.push(projected.as_os_str().to_owned());
        None
    };
    args.push("--entrypoint".into());
    args.push("/usr/local/bin/python".into());
    args.push(image_id.into());
    for part in command {
        args.push((*part).into());
    }
    d.check_identity()?;
    d.run_os(&args, input, seconds).map(|_| ())
}

fn provision_managed_database(
    d: &Docker, root: &Path, i: &Installation, j: &Journal,
) -> Result<()> {
    let deployment_env = verification::deployment_env(root)?;
    if crate::provisioning::app_secret_files_enabled(&deployment_env)? {
        return run_packaged_maintenance_job(
            d, root, i, j, "provision", PROVISION_MAINTENANCE_ENV_KEYS,
            &[("POSTGRES_HOST", "postgres"), ("POSTGRES_PORT", "5432")],
            &["/opt/factorix/infrastructure/docker/provision_managed_db.py", "provision"],
            300,
        );
    }
    compose_run_one_shot(
        d, root, &i.plan.project,
        &[
            "-e", "POSTGRES_HOST=postgres", "-e", "POSTGRES_PORT=5432",
            "--entrypoint", "/usr/local/bin/python", "app",
            "/opt/factorix/infrastructure/docker/provision_managed_db.py", "provision",
        ],
        300,
    )
}

fn migrate_managed_database(
    d: &Docker, root: &Path, i: &Installation, j: &Journal,
) -> Result<()> {
    let deployment_env = verification::deployment_env(root)?;
    if crate::provisioning::app_secret_files_enabled(&deployment_env)? {
        return run_packaged_maintenance_job(
            d, root, i, j, "migrate", MIGRATION_MAINTENANCE_ENV_KEYS,
            &[
                ("FACTORIX_SECURITY_PROFILE", "managed"),
                ("FACTORIX_SCHEMA_MODE", "migrate-only"),
                ("POSTGRES_HOST", "postgres"),
                ("POSTGRES_PORT", "5432"),
            ],
            &["/opt/factorix/infrastructure/docker/provision_managed_db.py", "migrate-managed"],
            600,
        );
    }
    compose_run_one_shot(
        d, root, &i.plan.project,
        &["-e", "FACTORIX_SCHEMA_MODE=migrate-only", "app"],
        600,
    )
}

// Bound the Docker Desktop bind/creation phase independently of the service readiness checks.
const WINDOWS_COLD_START_ALLOWANCE_SECS: u64 = 600;

const fn runtime_command_budget(base: u64, windows: bool) -> u64 {
    if windows { base + WINDOWS_COLD_START_ALLOWANCE_SECS } else { base }
}

fn timed_runtime_step<T>(root: &Path, j: &Journal, action: impl FnOnce() -> Result<T>) -> Result<T> {
    let started = jiff::Timestamp::now();
    let result = action();
    let outcome = match &result {
        Ok(_) => "completed",
        Err(error) if error.to_string().starts_with("Command timed out;") => "docker_timeout",
        Err(_) => "failed",
    };
    // Store only safe phase metadata, never command arguments, stderr, credentials or payloads.
    let timing = json!({"stage": j.stage, "started_at": started, "finished_at": jiff::Timestamp::now(), "outcome": outcome});
    let file = if j.stage == "VerifyingDatabaseRuntime" { "runtime-verify.json" } else { "runtime-start.json" };
    if let Err(error) = registry::write_json(&root.join(file), &timing) {
        if result.is_ok() {
            return Err(error.context("Cannot save runtime timing evidence"));
        }
    }
    result
}

const VERIFY_COMMAND: &[&str] = &["-m", "factorix.platform.schema_guard", "verify-stdin"];

fn verify_managed_runtime(d: &Docker, root: &Path, i: &Installation, j: &Journal) -> Result<()> {
    let env = verification::deployment_env(root)?;
    if crate::provisioning::app_secret_files_enabled(&env)? && manifest(root, i)?.capabilities.ota {
        return run_packaged_maintenance_job(
            d, root, i, j, "verify", &[],
            &[("FACTORIX_SECURITY_PROFILE", "managed"), ("FACTORIX_SCHEMA_MODE", "verify")],
            VERIFY_COMMAND, 120,
        );
    }
    // Earlier images do not support verify-stdin.
    let project = &i.plan.project;
    // Runtime verification deliberately does NOT receive installation.env: admin/migrator
    // credentials stay out of the app runtime and this one-shot verify container.
    d.compose_with_input(
        root,
        project,
        &[
            "run",
            "--no-tty",
            "--interactive=false",
            "--rm",
            "--no-deps",
            "--pull",
            "never",
            "--entrypoint",
            "/usr/local/bin/python",
            "app",
            "-m",
            "factorix.platform.schema_guard",
            "verify",
        ],
        // A closed pipe gives Compose EOF; Windows NUL stdin may keep it waiting.
        Some(b""),
        runtime_command_budget(120, cfg!(windows)),
    )?;
    Ok(())
}

fn start_core(
    d: &Docker,
    root: &Path,
    i: &Installation,
    j: &mut Journal,
    bootstrap: DatabaseBootstrap,
) -> Result<Value> {
    let m = manifest(root, i)?;
    assert_images(d, &m)?;
    let existing = project_containers_for_root(root, d, i, j)?;
    for svc in SERVICES {
        if !existing.contains_key(svc) {
            j.owned_resources.remove(&format!("container:{svc}"));
        }
    }
    j.intended_resources
        .insert("compose-up".into(), i.plan.fingerprint()?);
    crate::installation::cancel_boundary(root, j)?;
    j.stage(root, "StartingDatabases")?;
    d.check_identity()?;
    d.compose(
        root,
        &i.plan.project,
        &[
            "up",
            "-d",
            "--no-build",
            "--no-recreate",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "360",
            "postgres",
            "rabbitmq",
            "tdengine",
        ],
        390,
    )?;
    // Only an explicitly authorized fresh install (or durable resume of that exact incomplete
    // install journal, under the caller's daemon/instance locks and verified manifest hashes) may
    // rewrite managed database roles and run schema migrations/post-grants.
    if managed_database_bootstrap_allowed(bootstrap, j) {
        crate::installation::cancel_boundary(root, j)?;
        j.stage(root, "ProvisioningDatabase")?;
        d.check_identity()?;
        provision_managed_database(d, root, i, j)?;
        crate::installation::cancel_boundary(root, j)?;
        j.stage(root, "MigratingDatabase")?;
        d.check_identity()?;
        migrate_managed_database(d, root, i, j)?;
    }
    crate::installation::cancel_boundary(root, j)?;
    j.stage(root, "VerifyingDatabaseRuntime")?;
    timed_runtime_step(root, j, || verify_managed_runtime(d, root, i, j)).map_err(|error| {
        if cfg!(windows) && error.to_string().starts_with("Command timed out;") {
            return anyhow!(
                "Windows Docker Compose did not finish runtime schema verification within 720 seconds. \
                The database schema is not yet verified; the application was not started. \
                Check Docker Desktop and access to this installation's runtime file mounts. \
                Review the installation journal and reconcile the pending operation before using Retry in Manager."
            );
        }
        anyhow!(
            "Database schema verification failed for release {} (manifest Alembic head {}); refusing to start the application. \
             Start/restart/repair never mutate the schema implicitly; if a migration is required, run the explicit authorized \
             one-shot migration path (FACTORIX_SCHEMA_MODE=migrate-only with distinct migrator credentials and \
             provision_managed_db.py apply-grants), then retry. Cause: {error}",
            m.version,
            m.alembic_head
        )
    })?;
    crate::installation::check_boundary(root, j, true)?;
    j.stage(root, "StartingApplication")?;
    timed_runtime_step(root, j, || d.compose(
        root,
        &i.plan.project,
        &[
            "up",
            "-d",
            "--no-build",
            "--no-recreate",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "360",
        ],
        runtime_command_budget(390, cfg!(windows)),
    )).map_err(|error| {
        if cfg!(windows) && error.to_string().starts_with("Command timed out;") {
            anyhow!("Application startup timed out after 990 seconds. Check for pending Docker Desktop file sharing requests for this installation, then review the journal before retrying.")
        } else {
            error
        }
    })?;
    for (svc, id) in project_containers_for_root(root, d, i, j)? {
        j.owned_resources.insert(format!("container:{svc}"), id);
    }
    j.intended_resources.remove("compose-up");
    j.stage(root, "InfrastructureVerification")?;
    write_inventory(root, j)?;
    let out = verify(d, root, i, j)?;
    j.stage(
        root,
        if out["state"] == "AWAITING_FIRST_RUN" {
            "AwaitingFirstRun"
        } else {
            "FinalVerification"
        },
    )?;
    j.state = "COMPLETE".into();
    j.save(root)?;
    Ok(out)
}
pub fn start(
    d: &Docker,
    root: &Path,
    i: &Installation,
    j: &mut Journal,
    bootstrap: DatabaseBootstrap,
) -> Result<Value> {
    ensure!(
        !root.join(crate::registry::UPDATE_JOURNAL_FILE).exists(),
        "An update transaction is pending; reconcile it before starting the installation"
    );
    start_core(d, root, i, j, bootstrap)
}

pub(crate) fn inspect_installed_containers(
    d: &Docker,
    root: &Path,
    i: &Installation,
    j: &Journal,
    m: &Manifest,
) -> Result<BTreeMap<String, (String, String)>> {
    d.check_identity()?;
    let ids = project_containers_for_root(root, d, i, j)?;
    ensure!(ids.len() == 4, "Expected four owned service containers");
    let mut observed = BTreeMap::new();
    for (svc, id) in &ids {
        let approved = m
            .images
            .get(svc)
            .ok_or_else(|| anyhow!("Manifest has no image for {svc}"))?;
        let image_id = d.text(&["container", "inspect", "--format", "{{.Image}}", id])?;
        ensure!(
            approved.matches_engine_id(&image_id),
            "Running service image differs from confirmed release for {svc}"
        );
        let v = d.json(&["container", "inspect", "--format", "{{json .Mounts}}", id])?;
        let mounts = v
            .as_array()
            .ok_or_else(|| anyhow!("Docker returned invalid mount inventory"))?;
        let expected: &[(&str, &str)] = match svc.as_str() {
            "postgres" => &[("pg-data", "/var/lib/postgresql/data")],
            "rabbitmq" => &[("rmq-data", "/var/lib/rabbitmq")],
            "tdengine" => &[("td-data", "/var/lib/taos"), ("td-log", "/var/log/taos")],
            "app" => &[("app-data", "/data")],
            _ => unreachable!(),
        };
        let secret_mounts = if svc == "app" {
            let env = verification::deployment_env(root)?;
            if crate::provisioning::app_secret_files_enabled(&env)? {
                verification::verify_app_secret_mounts_for(root, mounts)?;
                verification::expected_app_secret_mount_count(root)?
            } else {
                0
            }
        } else {
            0
        };
        ensure!(
            mounts.len() == expected.len() + secret_mounts
                && expected.iter().all(|(n, at)| mounts
                    .iter()
                    .any(|m| m["Name"] == format!("{}-{n}", i.plan.project)
                        && m["Destination"] == *at
                        && m["Type"] == "volume")),
            "Observed mounts do not match distribution contract for {svc}"
        );
        let ports = d.json(&[
            "container",
            "inspect",
            "--format",
            "{{json .HostConfig.PortBindings}}",
            id,
        ])?;
        if svc == "app" {
            for (internal, host, port) in [
                ("8080/tcp", &i.plan.http_bind, i.plan.http_port),
                ("8443/tcp", &i.plan.https_bind, i.plan.https_port),
            ] {
                ensure!(
                    ports[internal].as_array().map_or(false, |a| a.len() == 1)
                        && ports[internal][0]["HostIp"] == *host
                        && ports[internal][0]["HostPort"] == port.to_string(),
                    "App port mapping differs from confirmed plan"
                );
            }
        } else {
            ensure!(
                ports.is_null() || ports.as_object().is_some_and(|p| p.is_empty()),
                "Unexpected published database port"
            );
        }
        observed.insert(svc.clone(), (id.clone(), image_id));
    }
    Ok(observed)
}

pub fn verify(d: &Docker, root: &Path, i: &Installation, j: &Journal) -> Result<Value> {
    let m = manifest(root, i)?;
    inspect_installed_containers(d, root, i, j, &m)?;
    verification::verify_runtime(d, root, &i.plan.project, &m, &i.plan.url)
}

/// Docker reports a successful stop even after SIGKILL or a failed worker
/// drain. Only the app's exit state can distinguish those from a clean exit.
pub fn stop(d: &Docker, root: &Path, i: &mut Installation, j: &Journal) -> Result<()> {
    let ids = project_containers(d, i, j)?;
    ensure!(
        ids.contains_key("app") || !j.owned_resources.contains_key("container:app"),
        "The recorded application is missing. Check the installation before stopping its data services."
    );
    if let Err(error) = stop_services(d, &ids, true) {
        i.state = "RECOVERY_REQUIRED".into();
        registry::write_json(&root.join("installation.json"), i)?;
        return Err(error.context(
            "Could not confirm a clean shutdown. Check container status and logs. Use Start to recover pending data, then verify live and replay queues."
        ));
    }
    Ok(())
}

fn stop_services(d: &Docker, ids: &BTreeMap<String, String>, verify_app: bool) -> Result<()> {
    let mut clean = true;
    for svc in SERVICES {
        if let Some(id) = ids.get(svc) {
            d.check_identity()?;
            d.run(&["stop", "--time", "25", id], None, 50)?;
            if svc == "app" && verify_app {
                d.check_identity()?;
                let state = d.json(&["container", "inspect", "--format", "{{json .State}}", id])?;
                // Preserve storage while the application might still be running.
                // If it has exited, finish stopping the requested data services
                // even when recovery will be required on the next start.
                ensure!(
                    state["Running"] == false
                        && matches!(state["Status"].as_str(), Some("exited" | "created")),
                    "Application did not reach a stopped state"
                );
                clean = state["ExitCode"].as_i64() == Some(0) && state["OOMKilled"] == false;
            }
        }
    }
    ensure!(clean, "Application exit was unsuccessful or could not be verified");
    Ok(())
}

pub fn uninstall_plan(
    d: &Docker,
    i: &Installation,
    j: &Journal,
    delete_data: bool,
) -> Result<Value> {
    let ids = project_containers(d, i, j)?;
    let network = format!("{}-net", i.plan.project);
    if let Some(obj) = object(d, "network", &network)? {
        check_owned(&obj, i, j, "network", &network)?;
        if let Some(attachments) = obj["Containers"].as_object() {
            ensure!(
                attachments.keys().all(|id| ids.values().any(|a| a == id)),
                "Network has an unrelated attachment; no removal was attempted"
            );
        }
    }
    let mut volumes = vec![];
    for suffix in VOLUMES {
        let name = format!("{}-{suffix}", i.plan.project);
        if let Some(v) = object(d, "volume", &name)? {
            check_owned(&v, i, j, "volume", &name)?;
            if delete_data {
                let attached = d.text(&[
                    "ps",
                    "-aq",
                    "--no-trunc",
                    "--filter",
                    &format!("volume={name}"),
                ])?;
                ensure!(
                    attached.lines().all(|x| ids.values().any(|a| a == x)),
                    "Data volume has an unrelated attachment; deletion blocked"
                );
            }
        }
        volumes.push(name);
    }
    Ok(
        json!({"instance":i.plan.id,"mode":if delete_data {"delete_data"} else {"keep_data"},"containers":ids,"network":network,"volumes":volumes,"package_sha256":i.plan.package_sha256,"secure_erase":false}),
    )
}

pub fn uninstall(
    d: &Docker,
    r: &Registry,
    root: &Path,
    i: &mut Installation,
    j: &mut Journal,
    delete_data: bool,
) -> Result<Value> {
    let plan = uninstall_plan(d, i, j, delete_data)?;
    let mode = if delete_data {
        "uninstall-delete-data"
    } else {
        "uninstall-keep-data"
    };
    ensure!(
        !j.kind.starts_with("uninstall-") || j.state == "COMPLETE" || j.kind == mode,
        "Resume the originally confirmed uninstall mode first"
    );
    crate::update_agent::unregister(i.plan.id, root, delete_data)?;
    let env_file = root.join(verification::ENV_FILE);
    let app_secret_files = if delete_data && env_file.exists() {
        registry::no_links(&env_file)?;
        ensure!(
            verification::hash(&env_file)? == i.env_sha256,
            "Installation environment changed; refusing uninstall secret-file cleanup"
        );
        let env = verification::deployment_env(root)?;
        crate::provisioning::app_secret_files_enabled(&env)?
    } else {
        false
    };
    j.kind = mode.into();
    j.state = "IN_PROGRESS".into();
    j.stage(root, "Stopping")?;
    // Removal can resume with already stopped or partially removed services.
    stop_services(d, &project_containers(d, i, j)?, false)?;
    for (svc, id) in project_containers_for_root(root, d, i, j)? {
        j.stage(root, &format!("Removing:{svc}"))?;
        d.check_identity()?;
        d.run(&["container", "rm", &id], None, 30)?;
    }
    let network = format!("{}-net", i.plan.project);
    if let Some(obj) = object(d, "network", &network)? {
        check_owned(&obj, i, j, "network", &network)?;
        j.stage(root, "RemovingNetwork")?;
        d.check_identity()?;
        d.run(
            &["network", "rm", &object_identity(&obj, "network")?],
            None,
            30,
        )?;
        ensure!(
            object(d, "network", &network)?.is_none(),
            "Project network remains after removal"
        );
    }
    if delete_data {
        for suffix in VOLUMES {
            let name = format!("{}-{suffix}", i.plan.project);
            if let Some(obj) = object(d, "volume", &name)? {
                check_owned(&obj, i, j, "volume", &name)?;
                ensure!(
                    d.text(&["ps", "-aq", "--filter", &format!("volume={name}")])?
                        .is_empty(),
                    "Volume acquired an attachment; removal blocked"
                );
                j.stage(root, &format!("Removing:{suffix}"))?;
                d.check_identity()?;
                d.run(&["volume", "rm", &name], None, 30)?;
                ensure!(
                    object(d, "volume", &name)?.is_none(),
                    "Target volume remains after removal"
                );
            }
        }
        if app_secret_files {
            let dir = crate::provisioning::runtime_secret_files_dir(root);
            if dir.exists() {
                registry::no_links(&dir)?;
                let meta = fs::symlink_metadata(&dir)?;
                ensure!(meta.file_type().is_dir(), "Runtime secret path is not a directory");
                for (_, name) in crate::provisioning::RUNTIME_SECRET_FILES {
                    let path = dir.join(name);
                    if path.exists() {
                        registry::no_links(&path)?;
                        let m = fs::symlink_metadata(&path)?;
                        ensure!(m.file_type().is_file(), "Preserving unexpected runtime secret path");
                        fs::remove_file(&path)?;
                    }
                }
                // Preserve any unexpected entries and remove only the now-empty owned directory.
                let _ = fs::remove_dir(&dir);
            }
        }
        for name in [
            "installation.env",
            "compose.yaml",
            "release-manifest.json",
            "resource-inventory.json",
            "runtime-verify.json",
            "runtime-start.json",
            "installation.json",
            "journal.json",
            crate::registry::UPDATE_JOURNAL_FILE,
            crate::verification::RELEASE_VERSIONS_FILE,
            crate::verification::UPDATE_SECRET_FILE,
        ] {
            let path = root.join(name);
            if path.exists() {
                registry::no_links(&path)?;
                let metadata = fs::symlink_metadata(&path)?;
                ensure!(
                    metadata.file_type().is_file(),
                    "Preserving unexpected non-file installation path"
                );
                fs::remove_file(path)?;
            }
        }
        let control = root.join("update-control");
        if control.try_exists()? {
            registry::no_links(&control)?;
            let mode = control.join("mode");
            if mode.try_exists()? {
                registry::no_links(&mode)?;
                ensure!(fs::read(&mode)? == b"run\n", "Preserving pending update control");
                fs::remove_file(mode)?;
            }
            let _ = fs::remove_dir(control);
        }
        // Never recurse through arbitrary files; preserve unexpected paths for the owner.
        if fs::read_dir(root)?.next().is_none() {
            fs::remove_dir(root)?;
        }
    } else {
        j.state = "COMPLETE".into();
        j.stage(root, "DataPreserved")?;
        i.state = "REMOVED_RUNTIME_DATA_PRESERVED".into();
        registry::write_json(&root.join("installation.json"), i)?;
    }
    r.update_index()?;
    Ok(
        json!({"instance":i.plan.id,"state":if delete_data {"REMOVED"} else {"REMOVED_RUNTIME_DATA_PRESERVED"},"plan":plan,"secure_erase":false}),
    )
}

/// Discovery is informational. Nothing observed here is adopted into the registry.
pub fn discover(d: &Docker, known: &[Installation]) -> Result<Vec<Value>> {
    let is_scope = |name: &str| name.to_ascii_lowercase().starts_with("factorix") || name.starts_with("dangtai-iiot");
    let known = |name: &str| known.iter().any(|i| i.plan.daemon_id == d.id && name.starts_with(&format!("{}-", i.plan.project)));
    let mut report = Vec::new();
    for (kind, args) in [
        ("container", vec!["ps", "-a", "--format", "{{.Names}}"]),
        ("volume", vec!["volume", "ls", "--format", "{{.Name}}"]),
        ("network", vec!["network", "ls", "--format", "{{.Name}}"]),
    ] {
        for name in d.text(&args)?.lines() {
            if is_scope(name) && !known(name) {
                report.push(json!({"kind":kind,"name":name,"state":"UNMANAGED_OR_UNKNOWN","protected":true}));
            }
        }
    }
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::configuration::{Plan, Settings};
    use crate::docker::{DockerRunner, Output};
    use crate::verification::Image;
    use std::{
        ffi::OsString,
        path::PathBuf,
        sync::{Arc, Mutex},
        time::Duration,
    };

    struct RecordingDocker {
        daemon_id: String,
        verify_success: bool,
        instance_id: String,
        provisioning_id: String,
        operation_id: String,
        network_name: String,
        calls: Mutex<Vec<Vec<String>>>,
        env_snapshots: Mutex<Vec<String>>,
        stale_job: Mutex<Option<(String, Value)>>,
        compose_started: Mutex<bool>,
        image_identity: Mutex<String>,
    }

    impl RecordingDocker {
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl DockerRunner for RecordingDocker {
        fn invoke(
            &self,
            args: &[OsString],
            input: Option<&[u8]>,
            _timeout: Duration,
        ) -> Result<Output> {
            if args.first().is_some_and(|arg| arg == "compose")
                && args.iter().any(|arg| arg == "factorix.platform.schema_guard")
                && args.iter().any(|arg| arg == "verify")
            {
                assert_eq!(input, Some(&b""[..]));
            } else if args.iter().any(|arg| arg == "verify-stdin") {
                assert_eq!(input, Some(&b"postgresql+asyncpg://factorix_app:synthetic-app-password@postgres:5432/factorix"[..]));
                assert!(args.iter().any(|arg| arg == "--interactive"));
                assert!(!args.iter().any(|arg| arg == "--env-file" || arg == "--mount"
                    || arg.to_string_lossy().contains("password")));
            } else {
                assert!(input.is_none());
            }
            let args: Vec<String> = args
                .iter()
                .map(|arg| arg.to_string_lossy().into_owned())
                .collect();
            self.calls.lock().unwrap().push(args.clone());
            let first = args.first().map(String::as_str).unwrap_or("");
            let mut success = true;
            let mut stdout = Vec::new();
            let pg_id = "1".repeat(64);
            let rabbit_id = "2".repeat(64);
            let td_id = "3".repeat(64);
            let project_labels = |service: &str| -> Value {
                json!({
                    "com.factorix.managed": "true",
                    "com.factorix.instance-id": self.instance_id,
                    "com.factorix.provisioning-id": self.operation_id,
                    "com.factorix.release-version": "0.1.0",
                    "com.docker.compose.service": service,
                })
            };
            let endpoint = |id: &str, alias: Option<&str>| -> Value {
                let mut aliases = vec![id.to_string()];
                let mut dns = vec![id.to_string()];
                if let Some(alias) = alias {
                    aliases.insert(0, alias.into());
                    dns.insert(0, alias.into());
                }
                json!({"NetworkID": "net-fixture-id", "Aliases": aliases, "DNSNames": dns})
            };
            match first {
                "info" => stdout = format!("{}\n", self.daemon_id).into_bytes(),
                "ps" => {
                    if args.iter().any(|arg| arg == "-a") {
                        if let Some((name, _)) = self.stale_job.lock().unwrap().as_ref() {
                            stdout = format!("{name}\n").into_bytes();
                        }
                    } else if *self.compose_started.lock().unwrap()
                        && args.iter().any(|arg| arg.contains("label=com.docker.compose.project="))
                    {
                        stdout = format!("{pg_id}\n{rabbit_id}\n{td_id}\n").into_bytes();
                    }
                }
                "image" => {
                    if let Some(alias) = args
                        .iter()
                        .find_map(|arg| arg.strip_prefix("reference="))
                    {
                        let image_id = self.image_identity.lock().unwrap().clone();
                        stdout = format!("{alias} {image_id}\n").into_bytes();
                    }
                }
                "container" => {
                    let service = if args.last().map(String::as_str) == Some(pg_id.as_str()) {
                        "postgres"
                    } else if args.last().map(String::as_str) == Some(rabbit_id.as_str()) {
                        "rabbitmq"
                    } else {
                        "tdengine"
                    };
                    stdout = serde_json::to_vec(&project_labels(service))?;
                }
                "network" => match args.get(1).map(String::as_str) {
                    Some("ls") => stdout = format!("{}\n", self.network_name).into_bytes(),
                    Some("inspect") => {
                        let mut containers = serde_json::Map::new();
                        for (id, alias) in [(&pg_id, Some("postgres")), (&rabbit_id, None), (&td_id, None)] {
                            containers.insert(id.clone(), endpoint(id, alias));
                        }
                        stdout = serde_json::to_vec(&json!({
                            "Id": "net-fixture-id",
                            "Labels": {
                                "com.factorix.managed": "true",
                                "com.factorix.instance-id": self.instance_id,
                                "com.factorix.provisioning-id": self.provisioning_id,
                            },
                            "Containers": containers,
                        }))?
                    }
                    _ => {}
                },
                "inspect" => {
                    let target = args.last().map(String::as_str).unwrap_or("");
                    if let Some((name, value)) = self.stale_job.lock().unwrap().as_ref() {
                        if target == name.as_str() {
                            stdout = serde_json::to_vec(value)?;
                        }
                    }
                    if target == pg_id || target == rabbit_id || target == td_id {
                        let (service, alias) = if target == pg_id {
                            ("postgres", Some("postgres"))
                        } else if target == rabbit_id {
                            ("rabbitmq", None)
                        } else {
                            ("tdengine", None)
                        };
                        let mut networks = serde_json::Map::new();
                        networks.insert(self.network_name.clone(), endpoint(target, alias));
                        stdout = serde_json::to_vec(&json!({
                            "Id": target,
                            "Image": self.image_identity.lock().unwrap().clone(),
                            "State": {"Running": true, "Status": "running", "Health": {"Status": "healthy"}},
                            "Config": {"Labels": project_labels(service)},
                            "HostConfig": {"NetworkMode": self.network_name},
                            "NetworkSettings": {"Networks": networks},
                        }))?
                    }
                }
                "rm" => {
                    let mut guard = self.stale_job.lock().unwrap();
                    if guard.as_ref().is_some_and(|(_, value)| {
                        value["Id"].as_str() == args.get(1).map(String::as_str)
                    }) {
                        *guard = None;
                    }
                }
                "run" => {
                    if args.iter().any(|arg| arg == "verify-stdin") {
                        success = self.verify_success;
                    }
                    if let Some(path) = args
                        .windows(2)
                        .find(|pair| pair[0] == "--env-file")
                        .map(|pair| pair[1].clone())
                    {
                        self.env_snapshots
                            .lock()
                            .unwrap()
                            .push(std::fs::read_to_string(path)?);
                    }
                }
                "compose" => {
                    if args.iter().any(|arg| arg == "postgres")
                        && args.iter().any(|arg| arg == "tdengine")
                        && args.iter().any(|arg| arg == "up")
                    {
                        *self.compose_started.lock().unwrap() = true;
                    }
                    if args.iter().any(|arg| arg.ends_with("schema_guard"))
                        && args.iter().any(|arg| arg == "verify")
                    {
                        let app = args.iter().position(|arg| arg == "app").unwrap();
                        assert!(args[..app].iter().any(|arg| arg == "--no-tty"));
                        assert!(args[..app].iter().any(|arg| arg == "--interactive=false"));
                        assert!(!args.iter().any(|arg| arg == "--env-from-file"));
                        success = self.verify_success;
                    }
                }
                _ => {}
            }
            Ok(Output { success, stdout })
        }
    }

    fn classify(call: &[String]) -> &'static str {
        let first = call.first().map(String::as_str).unwrap_or("");
        if first == "run" {
            return if call.iter().any(|arg| arg == "verify-stdin") {
                "verify-schema"
            } else if call.iter().any(|arg| arg == "migrate-managed") {
                "migrate"
            } else if call.iter().any(|arg| arg.ends_with("provision_managed_db.py"))
                && call.iter().any(|arg| arg == "provision")
            {
                "provision"
            } else {
                "other"
            };
        }
        if first != "compose" {
            return "other";
        }
        if call.iter().any(|arg| arg.ends_with("provision_managed_db.py")) {
            "provision"
        } else if call
            .iter()
            .any(|arg| arg == "FACTORIX_SCHEMA_MODE=migrate-only")
        {
            "migrate"
        } else if call.iter().any(|arg| arg.ends_with("schema_guard"))
            && call.iter().any(|arg| arg == "verify")
        {
            "verify-schema"
        } else if call.iter().any(|arg| arg == "postgres")
            && call.iter().any(|arg| arg == "tdengine")
        {
            "start-databases"
        } else if call.iter().any(|arg| arg == "--wait") {
            "start-application"
        } else {
            "other"
        }
    }

    fn fixture(
        kind: &str,
        state: &str,
    ) -> Result<(
        tempfile::TempDir,
        PathBuf,
        Installation,
        Journal,
        Docker,
        Arc<RecordingDocker>,
    )> {
        let dir = tempfile::tempdir()?;
        let root = dir.path().to_path_buf();
        let id = Uuid::new_v4();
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
            package_sha256: "fixture".into(),
        };
        registry::write(&root.join("compose.yaml"), b"name: fixture\n")?;
        registry::write(&root.join("installation.env"), b"FX_PROJECT_NAME=fixture\n")?;
        let image_id = format!("sha256:{}", "a".repeat(64));
        let mut images = BTreeMap::new();
        for (name, alias) in [
            ("app", "factorix/app:0.1.0"),
            ("postgres", "factorix/postgres:17"),
            ("rabbitmq", "factorix/rabbitmq:4"),
            ("tdengine", "factorix/tdengine:3"),
        ] {
            images.insert(
                name.to_string(),
                Image {
                    alias: alias.into(),
                    image_id: image_id.clone(),
                    manifest_digest: None,
                },
            );
        }
        let manifest = Manifest {
            schema_version: 1,
            version: "0.1.0".into(),
            source_commit: "1234567".into(),
            alembic_head: "0027_rbac_roles".into(),
            images,
            capabilities: Default::default(),
        };
        registry::write_json(&root.join("release-manifest.json"), &manifest)?;
        let i = Installation {
            schema_version: 1,
            plan: plan.clone(),
            release_version: "0.1.0".into(),
            state: "IN_PROGRESS".into(),
            compose_sha256: verification::hash(&root.join("compose.yaml"))?,
            env_sha256: verification::hash(&root.join("installation.env"))?,
            manifest_sha256: verification::hash(&root.join("release-manifest.json"))?,
        };
        let mut j = Journal::new(&plan, kind)?;
        j.state = state.into();
        j.save(&root)?;
        let recorder = Arc::new(RecordingDocker {
            daemon_id: "fixture-daemon".into(),
            verify_success: false,
            instance_id: plan.id.to_string(),
            provisioning_id: plan.id.to_string(),
            operation_id: j.operation_id.to_string(),
            network_name: format!("{}-net", plan.project),
            calls: Mutex::new(Vec::new()),
            env_snapshots: Mutex::new(Vec::new()),
            stale_job: Mutex::new(None),
            compose_started: Mutex::new(false),
            image_identity: Mutex::new(image_id),
        });
        let d = Docker::with_mock("fixture-daemon", recorder.clone());
        Ok((dir, root, i, j, d, recorder))
    }

    fn packaged_fixture(
        kind: &str,
        state: &str,
    ) -> Result<(
        tempfile::TempDir,
        PathBuf,
        Installation,
        Journal,
        Docker,
        Arc<RecordingDocker>,
    )> {
        let (dir, root, mut i, mut j, d, recorder) = fixture(kind, state)?;
        let manifest_path = root.join("release-manifest.json");
        let mut image: Manifest = registry::read_json(&manifest_path)?;
        image.capabilities.ota = true;
        registry::write_json(&manifest_path, &image)?;
        i.manifest_sha256 = verification::hash(&manifest_path)?;
        let mut env = BTreeMap::new();
        for (key, value) in [
            ("FX_PROJECT_NAME", i.plan.project.as_str()),
            ("FX_APP_SECRET_FILES", "1"),
            ("POSTGRES_USER", "factorix"),
            ("POSTGRES_DB", "factorix"),
            ("POSTGRES_PASSWORD", "synthetic-admin-password"),
            ("POSTGRES_APP_PASSWORD", "synthetic-app-password"),
            ("POSTGRES_MIGRATOR_PASSWORD", "synthetic-migrator-password"),
            ("FACTORIX_MIGRATION_DATABASE_URL", "postgresql+asyncpg://factorix_migrator:synthetic-migrator-password@postgres:5432/factorix"),
            ("FACTORIX_DATABASE_URL", "postgresql+asyncpg://factorix_app:synthetic-app-password@postgres:5432/factorix"),
            ("FACTORIX_RABBITMQ_URL", "amqp://factorix_mq:synthetic-mq-password@rabbitmq:5672/"),
            ("FACTORIX_TDENGINE_DSN", "taosws://root:synthetic-td-password@tdengine:6041"),
            ("FACTORIX_DATA_KEY", "runtime-canary-data-key"),
            ("FACTORIX_BOOTSTRAP_TOKEN", "runtime-canary-bootstrap-token"),
        ] {
            env.insert(key.into(), value.into());
        }
        let body: String = env.iter().map(|(k, v)| format!("{k}={v}\n")).collect();
        let env_path = root.join("installation.env");
        registry::write(&env_path, body.as_bytes())?;
        i.env_sha256 = verification::hash(&env_path)?;
        crate::provisioning::write_runtime_secret_files(&root, &env)?;
        let network_name = format!("{}-net", i.plan.project);
        j.owned_resources
            .insert(network_name, "net-fixture-id".into());
        j.save(&root)?;
        Ok((dir, root, i, j, d, recorder))
    }

    fn assert_minimal_packaged_job(
        call: &[String],
        kind: &str,
        i: &Installation,
        j: &Journal,
        image_id: &str,
    ) {
        assert_eq!(call.first().map(String::as_str), Some("run"));
        let name_index = call.iter().position(|a| a == "--name").unwrap();
        assert_eq!(call[name_index + 1], format!("{}-maint-{kind}", i.plan.project));
        let network_index = call.iter().position(|a| a == "--network").unwrap();
        assert_eq!(call[network_index + 1], "net-fixture-id");
        let command_token = if kind == "migrate" { "migrate-managed" } else { kind };
        for required in [
            "--rm", "--pull", "--read-only", "--cap-drop", "--security-opt",
            "--tmpfs", "--env-file", "--entrypoint", image_id,
            "/tmp:rw,noexec,nosuid,size=16m,mode=1777",
            "/data:rw,noexec,nosuid,size=16m,mode=1777",
            "/usr/local/bin/python",
            "/opt/factorix/infrastructure/docker/provision_managed_db.py",
            command_token,
        ] {
            assert!(call.iter().any(|arg| arg == required), "missing {required}: {call:?}");
        }
        assert!(!call.iter().any(|arg| ["--volume", "-v", "--mount", "--publish", "-p", "--privileged", "--env-from-file"].contains(&arg.as_str())));
        assert!(!call.iter().any(|arg| arg.contains("/run/secrets") || arg.contains("runtime-secrets") || arg.contains("app-data") || arg.ends_with("_FILE") || arg.contains("runtime-canary")));
        for (key, value) in maintenance_labels(i, j, kind) {
            assert!(call.iter().any(|arg| arg == &format!("{key}={value}")), "missing label {key}");
        }
        let env_snapshots = call.iter().any(|arg| arg == "POSTGRES_DB=factorix");
        let _ = env_snapshots;
    }

    #[test]
    fn packaged_fresh_maintenance_jobs_are_mounted_minimal_and_use_migrator_only() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = packaged_fixture("install", "IN_PROGRESS")?;
        let error = start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall)
            .expect_err("schema verification failure must refuse startup");
        assert!(error.to_string().contains("schema verification failed"));
        let calls = recorder.calls();
        let image_id = format!("sha256:{}", "a".repeat(64));
        let provision = calls
            .iter()
            .find(|call| classify(call) == "provision")
            .expect("direct provision call");
        let migrate = calls
            .iter()
            .find(|call| classify(call) == "migrate")
            .expect("direct migrate call");
        assert_minimal_packaged_job(provision, "provision", &i, &j, &image_id);
        assert_minimal_packaged_job(migrate, "migrate", &i, &j, &image_id);
        let verify = calls.iter().find(|args| classify(args) == "verify-schema").unwrap();
        assert_eq!(verify[0], "run");
        for flag in ["--read-only", "--interactive", "--rm", &image_id, "net-fixture-id", "verify-stdin"] {
            assert!(verify.iter().any(|arg| arg == flag));
        }
        for expected_fixed in [
            "FACTORIX_SECURITY_PROFILE=managed",
            "FACTORIX_SCHEMA_MODE=migrate-only",
            "POSTGRES_HOST=postgres",
            "POSTGRES_PORT=5432",
        ] {
            assert!(migrate.iter().any(|arg| arg == expected_fixed));
        }
        assert!(provision.iter().any(|arg| arg == "POSTGRES_HOST=postgres"));
        assert!(provision.iter().any(|arg| arg == "POSTGRES_PORT=5432"));
        let snapshots = recorder.env_snapshots.lock().unwrap().clone();
        assert_eq!(snapshots.len(), 2);
        assert_eq!(
            snapshots[0],
            "POSTGRES_USER=factorix\nPOSTGRES_DB=factorix\nPOSTGRES_PASSWORD=synthetic-admin-password\nPOSTGRES_APP_PASSWORD=synthetic-app-password\nPOSTGRES_MIGRATOR_PASSWORD=synthetic-migrator-password\n"
        );
        assert_eq!(
            snapshots[1],
            "FACTORIX_MIGRATION_DATABASE_URL=postgresql+asyncpg://factorix_migrator:synthetic-migrator-password@postgres:5432/factorix\nPOSTGRES_DB=factorix\n"
        );
        assert!(!snapshots.join("").contains("runtime-canary"));
        assert!(!root.read_dir()?.any(|entry| entry.unwrap().file_name().to_string_lossy().starts_with(".factorix-maintenance-")));
        Ok(())
    }

    fn stale_job_fixture(
        i: &Installation,
        j: &Journal,
        kind: &str,
        operation_id: &str,
        id: &str,
        running: bool,
        network_name: &str,
    ) -> (String, Value) {
        let name = maintenance_job_name(i, kind);
        let mut labels = serde_json::Map::new();
        for (key, value) in maintenance_labels(i, j, kind) {
            labels.insert(
                key.into(),
                if key == "com.factorix.operation-id" {
                    json!(operation_id)
                } else {
                    json!(value)
                },
            );
        }
        let image_id = format!("sha256:{}", "a".repeat(64));
        let command = if kind == "migrate" { "migrate-managed" } else { "provision" };
        (
            name.clone(),
            json!({
                "Name": format!("/{name}"),
                "Id": id,
                "Image": image_id,
                "Config": {
                    "Image": image_id,
                    "Entrypoint": ["/usr/local/bin/python"],
                    "Cmd": ["/opt/factorix/infrastructure/docker/provision_managed_db.py", command],
                    "Labels": labels,
                },
                "HostConfig": {"ReadonlyRootfs": true, "NetworkMode": network_name},
                "NetworkSettings": {"Networks": {network_name: {"NetworkID": "net-fixture-id"}}},
                "State": {"Running": running, "Status": if running { "running" } else { "exited" }},
            }),
        )
    }

    #[test]
    fn packaged_maintenance_preserves_running_foreign_or_invalid_jobs() -> Result<()> {
        for fault in ["running", "foreign", "short-id", "network"] {
            let (_dir, root, i, mut j, d, recorder) = packaged_fixture("install", "IN_PROGRESS")?;
            let operation = if fault == "foreign" {
                uuid::Uuid::new_v4().to_string()
            } else {
                j.operation_id.to_string()
            };
            let id = if fault == "short-id" { "sha256:".to_string() + &"b".repeat(64) } else { "b".repeat(64) };
            let network_name = if fault == "network" { "other-network".to_string() } else { format!("{}-net", i.plan.project) };
            let (name, job) = stale_job_fixture(
                &i, &j, "provision", &operation, &id, fault == "running", &network_name,
            );
            *recorder.stale_job.lock().unwrap() = Some((name, job));
            let error = start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall)
                .expect_err("running, foreign or mismatched privileged maintenance container must block");
            let message = error.to_string();
            let expected = match fault {
                "running" => "still running",
                "foreign" => "different-operation",
                "short-id" => "full immutable identity",
                _ => "configuration differs",
            };
            assert!(message.contains(expected), "{fault}: {message}");
            assert!(!recorder.calls().iter().any(|call| call.first().map(String::as_str) == Some("run") || call.first().map(String::as_str) == Some("rm")));
        }
        Ok(())
    }

    #[test]
    fn packaged_maintenance_removes_only_exact_exited_owned_job_by_id() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = packaged_fixture("install", "IN_PROGRESS")?;
        let id = "b".repeat(64);
        let (name, job) = stale_job_fixture(
            &i, &j, "provision", &j.operation_id.to_string(), &id, false,
            &format!("{}-net", i.plan.project),
        );
        *recorder.stale_job.lock().unwrap() = Some((name, job));
        assert!(start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall).is_err());
        let calls = recorder.calls();
        let rm = calls
            .iter()
            .position(|call| call.first().map(String::as_str) == Some("rm"))
            .expect("exact ID removal call");
        assert_eq!(calls[rm], vec!["rm".to_string(), id.clone()]);
        let first_provision = calls
            .iter()
            .position(|call| classify(call) == "provision")
            .expect("direct provision call");
        assert!(rm < first_provision);
        assert!(recorder.env_snapshots.lock().unwrap().len() == 2);
        Ok(())
    }

    #[test]
    fn packaged_maintenance_uses_observed_engine_manifest_identity() -> Result<()> {
        let (_dir, root, mut i, mut j, d, recorder) = packaged_fixture("install", "IN_PROGRESS")?;
        let manifest_id = format!("sha256:{}", "b".repeat(64));
        let mut m: Manifest = registry::read_json(&root.join("release-manifest.json"))?;
        for image in m.images.values_mut() {
            image.manifest_digest = Some(manifest_id.clone());
        }
        registry::write_json(&root.join("release-manifest.json"), &m)?;
        i.manifest_sha256 = verification::hash(&root.join("release-manifest.json"))?;
        *recorder.image_identity.lock().unwrap() = manifest_id.clone();
        let error = start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall)
            .expect_err("schema verification failure must refuse startup");
        assert!(error.to_string().contains("schema verification failed"));
        let calls = recorder.calls();
        let provision = calls.iter().find(|call| classify(call) == "provision").expect("direct provision call");
        let migrate = calls.iter().find(|call| classify(call) == "migrate").expect("direct migrate call");
        assert_minimal_packaged_job(provision, "provision", &i, &j, &manifest_id);
        assert_minimal_packaged_job(migrate, "migrate", &i, &j, &manifest_id);
        let config_id = format!("sha256:{}", "a".repeat(64));
        for call in calls.iter().filter(|call| call.first().map(String::as_str) == Some("run")) {
            assert!(!call.iter().any(|arg| arg == &config_id || arg == "factorix/app:0.1.0"), "{call:?}");
        }
        Ok(())
    }

    #[test]
    fn packaged_maintenance_refuses_unverified_engine_image_before_run() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = packaged_fixture("install", "IN_PROGRESS")?;
        *recorder.image_identity.lock().unwrap() = format!("sha256:{}", "c".repeat(64));
        assert!(start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall).is_err());
        assert!(!recorder.calls().iter().any(|call| call.first().map(String::as_str) == Some("run")));
        Ok(())
    }

    #[test]
    fn postgres_endpoint_validation_rejects_ambiguity_and_unhealthy_targets() {
        let pg_id = "1".repeat(64);
        let rabbit_id = "2".repeat(64);
        let td_id = "3".repeat(64);
        let network_name = "factorix-abc-net";
        let network_id = "net-fixture-id";
        let image_id = format!("sha256:{}", "a".repeat(64));
        let manifest_id = format!("sha256:{}", "d".repeat(64));
        let pg_image = verification::Image {
            alias: "factorix/postgres:17".into(),
            image_id: image_id.clone(),
            manifest_digest: Some(manifest_id.clone()),
        };
        let ids: BTreeMap<String, String> = [
            ("postgres".into(), pg_id.clone()),
            ("rabbitmq".into(), rabbit_id.clone()),
            ("tdengine".into(), td_id.clone()),
        ].into_iter().collect();
        let base_pg = json!({
            "Id": pg_id,
            "Image": image_id,
            "State": {"Running": true, "Health": {"Status": "healthy"}},
            "HostConfig": {"NetworkMode": network_name},
            "NetworkSettings": {"Networks": {network_name: {"NetworkID": network_id, "Aliases": ["postgres"], "DNSNames": [pg_id]}}},
        });
        let base_other = |id: &str, alias: Option<&str>| json!({
            "Id": id,
            "NetworkSettings": {"Networks": {network_name: {"NetworkID": network_id, "Aliases": [id, alias.unwrap_or("x")], "DNSNames": []}}},
        });
        let others = vec![
            (rabbit_id.clone(), base_other(&rabbit_id, None)),
            (td_id.clone(), base_other(&td_id, None)),
        ];
        let network = json!({"Containers": {pg_id.clone(): {}, rabbit_id.clone(): {}, td_id.clone(): {}}});
        validate_project_postgres_target(network_id, network_name, &ids, &base_pg, &network, &pg_image, &others, None).unwrap();
        let app_id = "4".repeat(64);
        let mut with_app = ids.clone();
        with_app.insert("app".into(), app_id.clone());
        let mut stopped = base_other(&app_id, None);
        stopped["State"] = json!({"Running": false, "Status": "exited"});
        stopped["NetworkSettings"]["Networks"][network_name]["NetworkID"] = json!("");
        let validate = |app: &Value, net: &Value, site: Option<&crate::docker::SiteBridge>| {
            let mut endpoints = others.clone();
            endpoints.push((app_id.clone(), app.clone()));
            validate_project_postgres_target(network_id, network_name, &with_app, &base_pg, net,
                &pg_image, &endpoints, site)
        };
        validate(&stopped, &network, None).unwrap();
        let mut running = base_other(&app_id, None);
        running["State"] = json!({"Running": true, "Status": "running"});
        assert!(validate(&running, &network, None).is_err());
        let mut attached = network.clone();
        attached["Containers"][&app_id] = json!({});
        let site = crate::docker::SiteBridge {
            name: "site".into(), id: "5".repeat(64), alias: "acq-north".into(), ot_endpoints: None,
        };
        running["NetworkSettings"]["Networks"]["site"] =
            json!({"NetworkID": site.id, "Aliases": [site.alias]});
        validate(&running, &attached, Some(&site)).unwrap();
        assert!(validate(&running, &attached, None).is_err());
        running["NetworkSettings"]["Networks"]["site"]["NetworkID"] = json!("wrong");
        assert!(validate(&running, &attached, Some(&site)).is_err());
        let mut manifest_pg = base_pg.clone();
        manifest_pg["Image"] = json!(manifest_id);
        validate_project_postgres_target(network_id, network_name, &ids, &manifest_pg, &network, &pg_image, &others, None).unwrap();
        let config_only = verification::Image { manifest_digest: None, ..pg_image.clone() };
        assert!(validate_project_postgres_target(network_id, network_name, &ids, &manifest_pg, &network, &config_only, &others, None).is_err());
        let mut bad_pg = Vec::new();
        let mut v = base_pg.clone(); v["State"]["Health"]["Status"] = json!("starting"); bad_pg.push(v);
        v = base_pg.clone(); v["State"]["Running"] = json!(false); bad_pg.push(v);
        v = base_pg.clone(); v["Image"] = json!(format!("sha256:{}", "c".repeat(64))); bad_pg.push(v);
        v = base_pg.clone(); v.as_object_mut().unwrap().remove("Image"); bad_pg.push(v);
        v = base_pg.clone(); v["Image"] = json!(42); bad_pg.push(v);
        v = base_pg.clone(); v["HostConfig"]["NetworkMode"] = json!("other"); bad_pg.push(v);
        v = base_pg.clone(); v["NetworkSettings"]["Networks"][network_name]["NetworkID"] = json!("other"); bad_pg.push(v);
        v = base_pg.clone(); v["NetworkSettings"]["Networks"][network_name]["Aliases"] = json!([]); v["NetworkSettings"]["Networks"][network_name]["DNSNames"] = json!([]); bad_pg.push(v);
        v = base_pg.clone(); v["NetworkSettings"]["Networks"]["extra"] = json!({}); bad_pg.push(v);
        for pg in bad_pg {
            assert!(validate_project_postgres_target(network_id, network_name, &ids, &pg, &network, &pg_image, &others, None).is_err());
        }
        let mut bad_net = network.clone();
        bad_net["Containers"]["foreign"] = json!({});
        assert!(validate_project_postgres_target(network_id, network_name, &ids, &base_pg, &bad_net, &pg_image, &others, None).is_err());
        let mut bad_others = others.clone();
        bad_others[0].1["NetworkSettings"]["Networks"][network_name]["Aliases"] = json!(["postgres"]);
        assert!(validate_project_postgres_target(network_id, network_name, &ids, &base_pg, &network, &pg_image, &bad_others, None).is_err());
        bad_others = others.clone();
        bad_others[1].1["NetworkSettings"]["Networks"][network_name]["NetworkID"] = json!("other");
        assert!(validate_project_postgres_target(network_id, network_name, &ids, &base_pg, &network, &pg_image, &bad_others, None).is_err());
    }

    #[test]
    fn runtime_timing_records_only_the_sanitized_failure_category() -> Result<()> {
        let (_dir, root, _i, mut j, _d, _recorder) = fixture("install", "IN_PROGRESS")?;
        j.stage = "VerifyingDatabaseRuntime".into();
        let result: Result<()> = timed_runtime_step(&root, &j, || Err(anyhow!("Command timed out; synthetic-private-output")));
        assert!(result.is_err());
        let value: Value = registry::read_json(&root.join("runtime-verify.json"))?;
        assert_eq!(value["outcome"], "docker_timeout");
        assert_eq!(value["stage"], "VerifyingDatabaseRuntime");
        assert!(!value.to_string().contains("synthetic-private-output"));
        assert!(value["started_at"].is_string() && value["finished_at"].is_string());
        Ok(())
    }

    #[test]
    fn only_windows_runtime_commands_get_the_cold_start_allowance() {
        assert_eq!(runtime_command_budget(120, true), 720);
        assert_eq!(runtime_command_budget(390, true), 990);
        assert_eq!(runtime_command_budget(120, false), 120);
        assert_eq!(runtime_command_budget(390, false), 390);
    }

    #[test]
    fn fresh_install_provisions_and_migrates_before_schema_verify() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = fixture("install", "IN_PROGRESS")?;
        let error = start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall)
            .expect_err("schema verification failure must refuse startup");
        let message = error.to_string();
        assert!(message.contains("schema verification failed"), "{message}");
        assert!(message.contains("migrate-only"), "{message}");
        let stages: Vec<&str> = recorder.calls().iter().map(|call| classify(call)).collect();
        let databases = stages
            .iter()
            .position(|stage| *stage == "start-databases")
            .expect("database startup call");
        let provision = stages
            .iter()
            .position(|stage| *stage == "provision")
            .expect("provision call");
        let migrate = stages
            .iter()
            .position(|stage| *stage == "migrate")
            .expect("migration call");
        let verify = stages
            .iter()
            .position(|stage| *stage == "verify-schema")
            .expect("schema verify call");
        assert!(databases < provision && provision < migrate && migrate < verify);
        assert!(!stages.contains(&"start-application"));
        Ok(())
    }

    #[test]
    fn restart_and_repair_verify_only_and_refuse_schema_mismatch() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = fixture("install", "IN_PROGRESS")?;
        j.completed_steps.push("FinalVerification".into());
        j.save(&root)?;
        let error = start_core(&d, &root, &i, &mut j, DatabaseBootstrap::VerifyOnly)
            .expect_err("schema mismatch must refuse startup");
        let message = error.to_string();
        assert!(message.contains("schema verification failed"), "{message}");
        assert!(message.contains("explicit authorized"), "{message}");
        assert!(message.contains("migrate-only"), "{message}");
        let stages: Vec<&str> = recorder.calls().iter().map(|call| classify(call)).collect();
        assert!(!stages.contains(&"provision"), "{stages:?}");
        assert!(!stages.contains(&"migrate"), "{stages:?}");
        assert!(stages.contains(&"verify-schema"), "{stages:?}");
        assert!(!stages.contains(&"start-application"), "{stages:?}");
        let persisted = Journal::read(&root, &i.plan)?;
        assert!(
            !persisted
                .completed_steps
                .iter()
                .any(|stage| stage == "ProvisioningDatabase" || stage == "MigratingDatabase")
        );
        assert_eq!(persisted.stage, "VerifyingDatabaseRuntime");
        Ok(())
    }

    #[test]
    fn fresh_bootstrap_requires_exact_incomplete_install_journal() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = fixture("repair", "IN_PROGRESS")?;
        assert!(start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall).is_err());
        let stages: Vec<&str> = recorder.calls().iter().map(|call| classify(call)).collect();
        assert!(!stages.contains(&"provision"), "{stages:?}");
        assert!(!stages.contains(&"migrate"), "{stages:?}");
        assert!(stages.contains(&"verify-schema"), "{stages:?}");

        let (_dir2, root2, i2, mut j2, d2, recorder2) = fixture("install", "COMPLETE")?;
        assert!(start_core(&d2, &root2, &i2, &mut j2, DatabaseBootstrap::FreshInstall).is_err());
        let stages2: Vec<&str> = recorder2.calls().iter().map(|call| classify(call)).collect();
        assert!(!stages2.contains(&"provision"), "{stages2:?}");
        assert!(!stages2.contains(&"migrate"), "{stages2:?}");
        Ok(())
    }

    #[test]
    fn failed_app_start_does_not_reopen_database_bootstrap_on_retry() -> Result<()> {
        let (_dir, root, _i, mut j, _d, _recorder) = fixture("install", "IN_PROGRESS")?;
        j.stage(&root, "VerifyingDatabaseRuntime")?;
        j.stage(&root, "StartingApplication")?;
        j.state = "FAILED".into();
        j.begin_attempt(&root)?;
        assert!(!managed_database_bootstrap_allowed(DatabaseBootstrap::FreshInstall, &j));
        assert!(!j.completed_steps.iter().any(|stage| stage == "StartingApplication"));
        Ok(())
    }

    #[test]
    fn post_migration_stage_blocks_fresh_bootstrap_on_resume() -> Result<()> {
        let (_dir, root, i, mut j, d, recorder) = fixture("install", "IN_PROGRESS")?;
        j.completed_steps.push("StartingApplication".into());
        j.stage = "InfrastructureVerification".into();
        j.save(&root)?;
        assert!(start_core(&d, &root, &i, &mut j, DatabaseBootstrap::FreshInstall).is_err());
        let stages: Vec<&str> = recorder.calls().iter().map(|call| classify(call)).collect();
        assert!(!stages.contains(&"provision"), "{stages:?}");
        assert!(!stages.contains(&"migrate"), "{stages:?}");
        assert!(stages.contains(&"verify-schema"), "{stages:?}");
        Ok(())
    }
    #[test]
    fn maintenance_env_projection_is_exact_and_fails_without_leaking_values() {
        let mut env = BTreeMap::new();
        for (key, value) in [
            ("POSTGRES_USER", "factorix"),
            ("POSTGRES_DB", "factorix"),
            ("POSTGRES_PASSWORD", "synthetic-admin-password"),
            ("POSTGRES_APP_PASSWORD", "synthetic-app-password"),
            ("POSTGRES_MIGRATOR_PASSWORD", "synthetic-migrator-password"),
            ("FACTORIX_MIGRATION_DATABASE_URL", "postgresql+asyncpg://migrator:synthetic@postgres/factorix"),
            ("FACTORIX_DATA_KEY", "synthetic-data-key"),
            ("FACTORIX_BOOTSTRAP_TOKEN", "synthetic-bootstrap-token"),
        ] {
            env.insert(key.into(), value.into());
        }
        let provision = projected_maintenance_env(&env, PROVISION_MAINTENANCE_ENV_KEYS).unwrap();
        assert_eq!(
            provision,
            "POSTGRES_USER=factorix\nPOSTGRES_DB=factorix\nPOSTGRES_PASSWORD=synthetic-admin-password\nPOSTGRES_APP_PASSWORD=synthetic-app-password\nPOSTGRES_MIGRATOR_PASSWORD=synthetic-migrator-password\n"
        );
        assert!(!provision.contains("FACTORIX_MIGRATION_DATABASE_URL"));
        assert!(!provision.contains("synthetic-data-key"));
        let migration = projected_maintenance_env(&env, MIGRATION_MAINTENANCE_ENV_KEYS).unwrap();
        assert_eq!(
            migration,
            "FACTORIX_MIGRATION_DATABASE_URL=postgresql+asyncpg://migrator:synthetic@postgres/factorix\nPOSTGRES_DB=factorix\n"
        );
        assert!(!migration.contains("synthetic-admin-password"));
        env.remove("POSTGRES_APP_PASSWORD");
        let error = projected_maintenance_env(&env, PROVISION_MAINTENANCE_ENV_KEYS).unwrap_err();
        assert!(error.to_string().contains("POSTGRES_APP_PASSWORD"));
        assert!(!error.to_string().contains("synthetic-admin-password"));
        env.insert("POSTGRES_APP_PASSWORD".into(), "line1\nline2".into());
        assert!(projected_maintenance_env(&env, PROVISION_MAINTENANCE_ENV_KEYS).is_err());
    }

    #[test]
    fn maintenance_env_file_is_owner_only_regular_and_removed_on_drop() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = write_maintenance_env(dir.path(), "KEY=synthetic-value\n")?;
        let meta = std::fs::symlink_metadata(&path)?;
        assert!(meta.file_type().is_file());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(meta.permissions().mode() & 0o077, 0);
        }
        assert_eq!(std::fs::read_to_string(&path)?, "KEY=synthetic-value\n");
        let owned = path.to_path_buf();
        drop(path);
        assert!(!owned.exists());
        Ok(())
    }

}
