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

pub fn project_containers(
    d: &Docker,
    i: &Installation,
    j: &Journal,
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
        ensure!(
            v["com.factorix.managed"] == "true"
                && v["com.factorix.instance-id"] == i.plan.id.to_string()
                && v["com.factorix.provisioning-id"] == j.operation_id.to_string()
                && v["com.factorix.release-version"] == i.release_version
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
const MIGRATION_MAINTENANCE_ENV_KEYS: &[&str] = &["FACTORIX_MIGRATION_DATABASE_URL"];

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

/// One-shot maintenance container inside the explicit Compose project/network. New packaged
/// installs receive only an owner-only projected key subset via `--env-from-file` (never argv);
/// legacy recorded installs without the file-secret marker retain the original custody file.
/// `--rm` prevents a fifth persistent service or a leftover project container.
fn compose_run_one_shot(
    d: &Docker,
    root: &Path,
    project: &str,
    extra: &[&str],
    env_keys: &[&str],
    seconds: u64,
) -> Result<()> {
    let deployment_env = verification::deployment_env(root)?;
    let projected = if crate::provisioning::app_secret_files_enabled(&deployment_env)? {
        Some(write_maintenance_env(
            root,
            &projected_maintenance_env(&deployment_env, env_keys)?,
        )?)
    } else {
        None
    };
    let env_path = match &projected {
        Some(path) => path
            .to_str()
            .ok_or_else(|| anyhow!("Transient maintenance environment path is not UTF-8"))?
            .to_owned(),
        None => deployment_env_path(root)?,
    };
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
    let result = d.compose(root, project, &args, seconds).map(|_| ());
    drop(projected);
    result
}

fn provision_managed_database(d: &Docker, root: &Path, project: &str) -> Result<()> {
    compose_run_one_shot(
        d,
        root,
        project,
        &[
            "-e",
            "POSTGRES_HOST=postgres",
            "-e",
            "POSTGRES_PORT=5432",
            "--entrypoint",
            "/usr/local/bin/python",
            "app",
            "/opt/factorix/infrastructure/docker/provision_managed_db.py",
            "provision",
        ],
        PROVISION_MAINTENANCE_ENV_KEYS,
        300,
    )
}

fn migrate_managed_database(d: &Docker, root: &Path, project: &str) -> Result<()> {
    compose_run_one_shot(
        d,
        root,
        project,
        &["-e", "FACTORIX_SCHEMA_MODE=migrate-only", "app"],
        MIGRATION_MAINTENANCE_ENV_KEYS,
        600,
    )
}

fn verify_managed_runtime(d: &Docker, root: &Path, project: &str) -> Result<()> {
    // Runtime verification deliberately does NOT receive installation.env: admin/migrator
    // credentials stay out of the app runtime and this one-shot verify container.
    d.compose(
        root,
        project,
        &[
            "run",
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
        120,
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
    let existing = project_containers(d, i, j)?;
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
        provision_managed_database(d, root, &i.plan.project)?;
        crate::installation::cancel_boundary(root, j)?;
        j.stage(root, "MigratingDatabase")?;
        d.check_identity()?;
        migrate_managed_database(d, root, &i.plan.project)?;
    }
    crate::installation::cancel_boundary(root, j)?;
    j.stage(root, "VerifyingDatabaseRuntime")?;
    verify_managed_runtime(d, root, &i.plan.project).map_err(|error| {
        anyhow!(
            "Database schema verification failed for release {} (manifest Alembic head {}); refusing to start the application. \
             Start/restart/repair never mutate the schema implicitly; if a migration is required, run the explicit authorized \
             one-shot migration path (FACTORIX_SCHEMA_MODE=migrate-only with distinct migrator credentials and \
             provision_managed_db.py apply-grants), then retry. Cause: {error}",
            m.version,
            m.alembic_head
        )
    })?;
    crate::installation::cancel_boundary(root, j)?;
    j.stage(root, "StartingApplication")?;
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
        ],
        390,
    )?;
    for (svc, id) in project_containers(d, i, j)? {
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
    start_core(d, root, i, j, bootstrap)
}

pub fn verify(d: &Docker, root: &Path, i: &Installation, j: &Journal) -> Result<Value> {
    let m = manifest(root, i)?;
    d.check_identity()?;
    let ids = project_containers(d, i, j)?;
    ensure!(ids.len() == 4, "Expected four owned service containers");
    for (svc, id) in &ids {
        let approved = m
            .images
            .get(svc)
            .ok_or_else(|| anyhow!("Manifest has no image for {svc}"))?;
        ensure!(
            approved.matches_engine_id(&d.text(&["container", "inspect", "--format", "{{.Image}}", id])?),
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
                verification::verify_app_secret_mounts(mounts)?;
                crate::provisioning::RUNTIME_SECRET_FILES.len()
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
    }
    verification::verify_runtime(d, root, &i.plan.project, &m, &i.plan.url)
}

pub fn stop(d: &Docker, i: &Installation, j: &Journal) -> Result<()> {
    let ids = project_containers(d, i, j)?;
    for svc in SERVICES {
        if let Some(id) = ids.get(svc) {
            d.check_identity()?;
            d.run(&["stop", "--time", "25", id], None, 50)?;
        }
    }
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
    stop(d, i, j)?;
    for (svc, id) in project_containers(d, i, j)? {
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
            "installation.json",
            "journal.json",
        ] {
            let path = root.join(name);
            if path.exists() {
                registry::no_links(&path)?;
                fs::remove_file(path)?;
            }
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
        calls: Mutex<Vec<Vec<String>>>,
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
            assert!(input.is_none());
            let args: Vec<String> = args
                .iter()
                .map(|arg| arg.to_string_lossy().into_owned())
                .collect();
            self.calls.lock().unwrap().push(args.clone());
            let first = args.first().map(String::as_str).unwrap_or("");
            let mut success = true;
            let mut stdout = Vec::new();
            match first {
                "info" => stdout = format!("{}\n", self.daemon_id).into_bytes(),
                "ps" => {}
                "image" => {
                    if let Some(alias) = args
                        .iter()
                        .find_map(|arg| arg.strip_prefix("reference="))
                    {
                        let image_id = format!("sha256:{}", "a".repeat(64));
                        stdout = format!("{alias} {image_id}\n").into_bytes();
                    }
                }
                "compose" => {
                    if args.iter().any(|arg| arg.ends_with("schema_guard"))
                        && args.iter().any(|arg| arg == "verify")
                    {
                        success = self.verify_success;
                    }
                }
                _ => {}
            }
            Ok(Output { success, stdout })
        }
    }

    fn classify(call: &[String]) -> &'static str {
        if call.first().map(String::as_str) != Some("compose") {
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
            calls: Mutex::new(Vec::new()),
        });
        let d = Docker::with_mock("fixture-daemon", recorder.clone());
        Ok((dir, root, i, j, d, recorder))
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
            "FACTORIX_MIGRATION_DATABASE_URL=postgresql+asyncpg://migrator:synthetic@postgres/factorix\n"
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
