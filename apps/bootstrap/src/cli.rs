use crate::{
    configuration::{AccessMode, Plan, Settings},
    docker::Docker,
    installation, preflight,
    registry::Registry,
    verification::Package,
    web,
};
use anyhow::{anyhow, ensure, Result};
use clap::{Args, Parser, Subcommand};
use serde_json::{json, Value};
use std::{
    net::Ipv4Addr,
    path::{Path, PathBuf},
    sync::{Mutex, OnceLock},
};
use uuid::Uuid;

#[derive(Parser)]
#[command(version, about = "FactoriX Setup and Manager")]
struct Cli {
    #[arg(long, global = true)]
    package: Option<PathBuf>,
    #[arg(long, global = true)]
    json: bool,
    #[command(subcommand)]
    command: Option<Commands>,
}
#[derive(Subcommand)]
enum Commands {
    Setup(Setup),
    Manager {
        #[arg(long)]
        no_browser: bool,
    },
    Preflight {
        #[arg(long)]
        probe: bool,
    },
    Status {
        #[arg(long)]
        instance: Option<Uuid>,
    },
    Start(Target),
    Stop(Target),
    Restart(Target),
    Doctor(Target),
    Repair(Target),
    Resume(Target),
    Storage(Target),
    Resources(Target),
    Verify(Target),
    Cleanup {
        #[command(flatten)]
        target: Target,
        #[arg(long)]
        dry_run: bool,
    },
    Uninstall {
        #[command(flatten)]
        target: Target,
        #[arg(long, conflicts_with = "delete_data")]
        keep_data: bool,
        #[arg(long)]
        delete_data: bool,
        #[arg(long)]
        confirm_delete: Option<String>,
        #[arg(long)]
        yes: bool,
        #[arg(long)]
        dry_run: bool,
    },
    /// Run the registered background updater for an existing installation.
    Agent(Target),
    Update(Update),
}
#[derive(Args)]
struct Update {
    #[command(subcommand)]
    command: UpdateCommand,
}
#[derive(Subcommand)]
enum UpdateCommand {
    /// Verify signed release metadata and plan an update (writes private state; --stage-image may fill Docker cache, never an installation)
    Check(UpdateCheck),
    /// Read local installation structure without authorizing an update
    InspectInstalled(Target),
    /// Refresh only the registered host Agent from the pending signed installation package
    RefreshAgent(Target),
    /// Report the compile-time public root pin without granting update authority
    TrustAnchor,
    /// Compare local installation metadata and runtime identity with a supplied pinned signed source (read-only)
    VerifyInstalledSource(VerifyInstalledSource),
    /// Verify a local installer ZIP's exact bytes against the active signed source and embedded build root (read-only)
    VerifyInstallationMedia(VerifyInstallationMedia),
}
#[derive(Clone, Copy, Debug, clap::ValueEnum)]
enum UpdateChannelArg {
    Staging,
    Internal,
}
impl From<UpdateChannelArg> for crate::release_channel::Channel {
    fn from(value: UpdateChannelArg) -> Self {
        match value {
            UpdateChannelArg::Staging => Self::Staging,
            UpdateChannelArg::Internal => Self::Internal,
        }
    }
}
#[derive(Args)]
struct UpdateCheck {
    #[arg(long, value_enum)]
    channel: UpdateChannelArg,
    #[arg(long)]
    repository: String,
    #[arg(long)]
    root: PathBuf,
    #[arg(long)]
    state_dir: PathBuf,
    /// Explicit isolated directory to verify and stage signed content for offline inspection
    #[arg(long)]
    artifact_out: Option<PathBuf>,
    /// Explicitly inspect/pull the signed application image into Docker cache only (normal Docker registry configuration applies; never applies an update)
    #[arg(long, requires = "installed_version", conflicts_with = "artifact_out")]
    stage_image: bool,
    /// Local installed version hint used only for forward SemVer comparison (never apply authority)
    #[arg(long)]
    installed_version: Option<String>,
    /// Reported diagnostic channel only; it does not grant update or apply authority
    #[arg(long, value_enum)]
    current_channel: Option<UpdateChannelArg>,
}
#[derive(Args)]
struct Target {
    #[arg(long)]
    instance: Uuid,
}
#[derive(Args)]
struct VerifyInstalledSource {
    #[arg(long)]
    instance: Uuid,
    #[arg(long, value_enum)]
    channel: UpdateChannelArg,
    /// Local metadata-only directory containing the signed channel repository
    #[arg(long)]
    repository: PathBuf,
    /// Optional diagnostic caller-supplied public root file; defaults to the embedded build pin
    #[arg(long)]
    root: Option<PathBuf>,
}
#[derive(Args)]
struct VerifyInstallationMedia {
    #[arg(long, value_enum)]
    channel: UpdateChannelArg,
    /// Local metadata-only directory containing the signed channel repository
    #[arg(long)]
    repository: PathBuf,
    /// Local installer ZIP bytes to compare with the active signed artifact (never unpacked or modified)
    #[arg(long)]
    zip: PathBuf,
}
#[derive(Args)]
struct Setup {
    #[arg(long)]
    no_browser: bool,
    #[arg(long)]
    non_interactive: bool,
    #[arg(long)]
    dry_run: bool,
    #[arg(long, default_value = "FactoriX Demo")]
    label: String,
    #[arg(long, value_enum, default_value = "local_only")]
    access_mode: AccessMode,
    #[arg(long)]
    http_port: Option<u16>,
    #[arg(long)]
    https_port: Option<u16>,
    #[arg(long)]
    lan_host: Option<String>,
    #[arg(long)]
    lan_ip: Option<Ipv4Addr>,
    #[arg(long)]
    subnet: Option<String>,
    #[arg(long)]
    no_restart: bool,
    #[arg(long)]
    allow_lan_http_demo: bool,
}
impl Setup {
    fn settings(self) -> Settings {
        Settings {
            label: self.label,
            access_mode: self.access_mode,
            http_port: self.http_port,
            https_port: self.https_port,
            lan_host: self.lan_host,
            lan_ip: self.lan_ip,
            subnet: self.subnet,
            restart_policy: if self.no_restart {
                "no"
            } else {
                "unless-stopped"
            }
            .into(),
            allow_lan_http_demo_ack: self.allow_lan_http_demo,
            ..Settings::default()
        }
    }
}
fn default_package() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    exe.parent()?
        .ancestors()
        .take(2)
        .find(|p| p.join("release/SHA256SUMS.txt").is_file())
        .map(Path::to_path_buf)
}
fn package(path: Option<&Path>) -> Result<Package> {
    Package::open(
        path.ok_or_else(|| anyhow!("Supply a verified extracted release package using --package"))?,
    )
}
fn instances(r: &Registry) -> Result<Value> {
    let (known, unavailable) = r.inventory()?;
    let discovery = Docker::local().and_then(|docker| crate::lifecycle::discover(&docker, &known));
    let installed = known.iter().map(|i| {
        let mut view = installation::instance_view(i);
        if let Some(summary) = crate::update_agent::maintenance::status(&r.instance(i.plan.id), i.plan.id) {
            view["agent_maintenance"] = json!(summary);
        }
        let status = r.instance(i.plan.id).join("update-status.json");
        if let Ok(value) = crate::registry::read_json::<Value>(&status) {
            view["update_phase"] = value["phase"].clone();
            view["update_time"] = value["updated_at"].clone();
        }
        view
    }).collect::<Vec<_>>();
    Ok(match discovery {
        Ok(items) => json!({"instances":installed,"unavailable":unavailable,"unmanaged":items,"discovery_status":"OBSERVED"}),
        Err(e) => json!({"instances":installed,"unavailable":unavailable,"unmanaged":[],"discovery_status":"NOT_VERIFIED","diagnostic":e.to_string()}),
    })
}

fn checks(d: &Docker, path: Option<&Path>) -> Result<Value> {
    let p = package(path)?;
    let checks = preflight::report(d, &p.root)?;
    Ok(
        json!({"blocked":preflight::blocked(&checks),"checks":checks,"package_sha256":p.fingerprint()?,"version":p.manifest.version,"package_profile":if p.manifest.is_online() {"online"} else {"offline"}}),
    )
}
fn target(d: &Docker, r: &Registry, p: Option<&Path>, t: Target, action: &str) -> Result<Value> {
    let p = if matches!(action, "repair" | "resume") {
        p.map(Package::open).transpose()?
    } else {
        None
    };
    installation::manage(d, r, t.instance, action, p.as_ref(), None, false)
}

fn serve_manager(path: Option<PathBuf>, browser: bool) -> Result<()> {
    let registry = Registry::open()?;
    for installation in registry.inventory()?.0 {
        // Recover independently, including the window where the marker is absent.
        if crate::update_agent::maintenance::resume(&registry, installation.plan.id).is_err() {
            eprintln!("Could not recover or restart the update Agent for {}", installation.plan.id);
        }
    }
    web::serve(path, browser)
}

fn execute(c: Cli) -> Result<Option<Value>> {
    let path = c.package.or_else(default_package);
    let p = path.as_deref();
    let command = match c.command {
        None => {
            serve_manager(path, true)?;
            return Ok(None);
        }
        Some(Commands::Agent(t)) => {
            crate::update_agent::run(t.instance)?;
            return Ok(None);
        }
        Some(Commands::Manager { no_browser }) => {
            serve_manager(path, !no_browser)?;
            return Ok(None);
        }
        Some(Commands::Update(u)) => {
            let output = match u.command {
                UpdateCommand::Check(c) => crate::release_channel::run_update_check(
                    crate::release_channel::UpdateCheckOptions {
                        channel: c.channel.into(),
                        repository: c.repository,
                        root: crate::release_channel::RootSource::CallerFile(c.root),
                        state_dir: c.state_dir,
                        artifact_out: c.artifact_out,
                        stage_image: c.stage_image,
                        installed_version: c.installed_version,
                        current_channel: c.current_channel.map(Into::into),
                    },
                )?,
                UpdateCommand::RefreshAgent(t) => {
                    crate::update_agent::maintenance::refresh(t.instance, &package(p)?)?
                }
                UpdateCommand::InspectInstalled(t) => {
                    let r = Registry::open()?;
                    let d = Docker::local()?;
                    installation::inspect_update_baseline(&d, &r, t.instance)?
                }
                UpdateCommand::TrustAnchor => crate::release_channel::trust_anchor_status()?,
                UpdateCommand::VerifyInstallationMedia(m) => {
                    crate::release_channel::verify_installation_media(
                        m.channel.into(),
                        &m.repository,
                        &m.zip,
                    )?
                }
                UpdateCommand::VerifyInstalledSource(s) => {
                    let root = s
                        .root
                        .map(crate::release_channel::RootSource::CallerFile)
                        .unwrap_or(crate::release_channel::RootSource::Embedded);
                    let source = crate::release_channel::verify_installation_source(
                        s.channel.into(),
                        &s.repository,
                        root,
                    )?;
                    let r = Registry::open()?;
                    let d = Docker::local()?;
                    installation::verify_installed_source(&d, &r, s.instance, &source)?
                }
            };
            return Ok(Some(output));
        }
        Some(Commands::Setup(s)) if !s.non_interactive && !s.dry_run => {
            web::serve(path, !s.no_browser)?;
            return Ok(None);
        }
        Some(command) => command,
    };
    let r = Registry::open()?;
    if let Commands::Status { instance: None } = command {
        return Ok(Some(instances(&r)?));
    }
    let d = Docker::local()?;
    let v = match command {
        Commands::Setup(s) => {
            let plan_only = s.dry_run;
            let p = package(p)?;
            let plan = Plan::new(&d, s.settings(), p.fingerprint()?)?;
            if plan_only {
                json!({"fingerprint":plan.fingerprint()?,"plan":plan})
            } else {
                installation::install(&d, &r, &p, plan)?
            }
        }
        Commands::Preflight { probe } => {
            let mut output = checks(&d, p)?;
            if probe && output["blocked"] != true {
                output["active_probe"] = active_probe(&d, &r, &package(p)?)?;
            }
            output
        }
        Commands::Status { instance: Some(id) } => {
            target(&d, &r, p, Target { instance: id }, "status")?
        }
        Commands::Start(t) => target(&d, &r, p, t, "start")?,
        Commands::Stop(t) => target(&d, &r, p, t, "stop")?,
        Commands::Restart(t) => target(&d, &r, p, t, "restart")?,
        Commands::Doctor(t) => target(&d, &r, p, t, "doctor")?,
        Commands::Repair(t) => target(&d, &r, p, t, "repair")?,
        Commands::Resume(t) => target(&d, &r, p, t, "resume")?,
        Commands::Storage(t) => target(&d, &r, p, t, "storage")?,
        Commands::Resources(t) => target(&d, &r, p, t, "resources")?,
        Commands::Verify(t) => target(&d, &r, p, t, "verify")?,
        Commands::Cleanup { target: t, dry_run } => target(
            &d,
            &r,
            p,
            t,
            if dry_run {
                "cleanup-preview"
            } else {
                "cleanup"
            },
        )?,
        Commands::Uninstall {
            target: t,
            delete_data,
            confirm_delete,
            yes,
            dry_run,
            ..
        } => {
            let preview = installation::manage(
                &d,
                &r,
                t.instance,
                "uninstall-preview",
                None,
                None,
                delete_data,
            )?;
            if dry_run || !yes {
                preview
            } else {
                ensure!(!delete_data||confirm_delete.as_deref()==Some("DELETE FACTORIX"),"Permanent uninstall requires --confirm-delete 'DELETE FACTORIX' with the exact instance UUID");
                installation::manage(
                    &d,
                    &r,
                    t.instance,
                    "uninstall",
                    None,
                    preview["fingerprint"].as_str(),
                    delete_data,
                )?
            }
        }
        _ => unreachable!(),
    };
    Ok(Some(v))
}

pub fn run() -> u8 {
    let cli = match Cli::try_parse() {
        Ok(c) => c,
        Err(e) => {
            let code = if e.use_stderr() { 2 } else { 0 };
            let _ = e.print();
            return code;
        }
    };
    let compact = cli.json;
    match execute(cli) {
        Ok(Some(out)) => {
            let out_json = if compact {
                serde_json::to_string(&out)
            } else {
                serde_json::to_string_pretty(&out)
            };
            match out_json {
                Ok(s) => println!("{s}"),
                Err(_) => return 3,
            }
            if out["blocked"] == true {
                2
            } else if out["state"] == "VERIFICATION_INCOMPLETE" {
                4
            } else {
                0
            }
        }
        Ok(None) => 0,
        Err(e) => {
            eprintln!("FactoriX: {e:#}");
            3
        }
    }
}

static REVIEWED: OnceLock<Mutex<Option<Plan>>> = OnceLock::new();
fn reviewed() -> &'static Mutex<Option<Plan>> {
    REVIEWED.get_or_init(|| Mutex::new(None))
}

pub fn web_action(path: Option<&Path>, name: &str, body: Value) -> Result<Value> {
    let operation = body["operation_id"].as_str().unwrap_or_default();
    if name == "cancel" {
        let id: Uuid = serde_json::from_value(body["instance"].clone())?;
        let accepted = crate::cancellation::request(id, operation);
        return Ok(if accepted {
            json!({"state":"CANCEL_REQUESTED", "instance":id, "accepted":true})
        } else {
            json!({"accepted":false, "message":"This attempt has no open cancellation window."})
        });
    }
    let r = Registry::open()?;
    if name == "instances" {
        return instances(&r);
    }
    let d = Docker::local()?;
    match name {
        "preflight" => checks(&d, path),
        "preflight-probe" => {
            let mut output = checks(&d, path)?;
            if output["blocked"] != true {
                output["active_probe"] = active_probe(&d, &r, &package(path)?)?;
            }
            Ok(output)
        },
        "plan" => {
            let p = package(path)?;
            let settings: Settings =
                serde_json::from_value(body.get("settings").cloned().unwrap_or_else(|| json!({})))?;
            let plan = Plan::new(&d, settings, p.fingerprint()?)?;
            let out = json!({"plan":plan,"fingerprint":plan.fingerprint()?});
            *reviewed()
                .lock()
                .map_err(|_| anyhow!("Plan review state unavailable"))? = Some(plan);
            Ok(out)
        }
        "install" => {
            let p = package(path)?;
            let plan = {
                let mut slot = reviewed()
                    .lock()
                    .map_err(|_| anyhow!("Plan review state unavailable"))?;
                let current = slot
                    .as_ref()
                    .ok_or_else(|| anyhow!("Review a new installation plan first"))?;
                ensure!(
                    body["fingerprint"].as_str() == Some(current.fingerprint()?.as_str()),
                    "Plan changed; review it again"
                );
                slot.take()
                    .ok_or_else(|| anyhow!("Plan was already submitted"))?
            };
            let _attempt = crate::cancellation::Attempt::start(plan.id, operation)?;
            installation::install(&d, &r, &p, plan)
        }
        "operation" => {
            let id: Uuid =
                serde_json::from_value(body.get("instance").cloned().unwrap_or(Value::Null))?;
            let (i, j) = installation::current(&d, &r, id)?;
            let sharing = cfg!(windows)
                && j.state == "IN_PROGRESS"
                && j.stage == "StartingApplication";
            Ok(json!({
                "instance": id, "stage": j.stage, "status": j.state, "state": i.state,
                "completed_steps": j.completed_steps, "docker_sharing_hint": sharing,
            }))
        }
        _ => {
            let id: Uuid =
                serde_json::from_value(body.get("instance").cloned().unwrap_or(Value::Null))?;
            if name == "start-first-run" {
                return installation::start_first_run(&d, &r, id);
            }
            let delete = body["delete_data"].as_bool().unwrap_or(false);
            ensure!(
                name != "uninstall" || !delete || body["confirm_delete"] == "DELETE FACTORIX",
                "Permanent uninstall requires typed confirmation"
            );
            let p = if matches!(name, "repair" | "resume") {
                path.map(Package::open).transpose()?
            } else {
                None
            };
            let _attempt = if matches!(name, "resume" | "repair" | "start" | "restart") {
                Some(crate::cancellation::Attempt::start(id, operation)?)
            } else {
                None
            };
            installation::manage(
                &d,
                &r,
                id,
                name,
                p.as_ref(),
                body["fingerprint"].as_str(),
                delete,
            )
        }
    }
}

fn active_probe(d: &Docker, r: &Registry, p: &Package) -> Result<Value> {
    use crate::{
        host,
        registry::{self, write_json},
    };
    r.init()?;
    let _lock = r.lock("local-daemon")?;
    d.check_identity()?;
    let online_image = if p.manifest.is_online() {
        let local = p.local_online_probe_postgres(d)?;
        if local.is_none() {
            return Ok(json!({
                "status": "SKIPPED",
                "reason": "No verified local PostgreSQL image is available for this explicit probe; Setup downloads official dependencies only after plan confirmation"
            }));
        }
        local
    } else {
        None
    };
    let dir = r.root.join("installations");
    let id = Uuid::new_v4();
    let name = format!("factorix-probe-{}", id.simple());
    let record = dir.join(format!("{name}.json"));
    host::secure_dir(&dir)?;
    write_json(
        &record,
        &json!({"id":id,"daemon":d.id,"name":name,"state":"PROBE_INTENT"}),
    )?;
    let owner = format!("com.factorix.probe={id}");
    let image = match online_image {
        Some(reference) => reference,
        None => p
            .manifest
            .images
            .get("postgres")
            .ok_or_else(|| anyhow!("Missing probe image"))?
            .alias
            .clone(),
    };
    let mut volume = false;
    let mut network = false;
    let mut container = false;
    let run = (|| -> Result<()> {
        if !p.manifest.is_online() {
            p.load(d)?;
        }
        ensure!(
            d.text(&["volume", "ls", "-q"])?.lines().all(|n| n != name),
            "Probe target volume already exists"
        );
        ensure!(
            d.text(&["network", "ls", "--format", "{{.Name}}"])?
                .lines()
                .all(|n| n != name),
            "Probe target network already exists"
        );
        d.run(&["volume", "create", "--label", &owner, &name], None, 20)?;
        volume = true;
        d.run(&["network", "create", "--label", &owner, &name], None, 20)?;
        network = true;
        let mount = format!("type=volume,src={name},dst=/var/lib/postgresql/data");
        d.run(&["container","create","--pull","never","--name",&name,"--label",&owner,"--network",&name,"--network-alias","fxprobe","--mount",&mount,"--entrypoint","/bin/sh",image.as_str(),"-ec","p=/var/lib/postgresql/data/factorix-test; printf ok > \"$p\"; test \"$(cat \"$p\")\" = ok; getent hosts fxprobe; ping -c 1 127.0.0.1 >/dev/null"],None,20)?;
        container = true;
        d.run(&["container", "start", "-a", &name], None, 30)?;
        ensure!(
            d.text(&[
                "container",
                "inspect",
                "--format",
                "{{.State.ExitCode}}",
                &name
            ])? == "0",
            "Temporary Docker probe did not pass"
        );
        Ok(())
    })();
    let mut failures = Vec::new();
    for (kind, created, format) in [
        (
            "container",
            container,
            "{{index .Config.Labels \"com.factorix.probe\"}}",
        ),
        (
            "network",
            network,
            "{{index .Labels \"com.factorix.probe\"}}",
        ),
        ("volume", volume, "{{index .Labels \"com.factorix.probe\"}}"),
    ] {
        if created
            && (d.check_identity().is_err()
                || d.text(&[kind, "inspect", "--format", format, &name])
                    .ok()
                    .as_deref()
                    != Some(id.to_string().as_str())
                || d.run(&[kind, "rm", &name], None, 30).is_err())
        {
            failures.push(kind);
        }
    }
    ensure!(
        failures.is_empty(),
        "Temporary probe cleanup incomplete; recorded resources retained for review: {}",
        failures.join(", ")
    );
    if run.is_ok() {
        registry::no_links(&record)?;
        std::fs::remove_file(record)?;
    }
    run?;
    Ok(
        json!({"status":"PASS","checks":["Docker writable named volume","Docker DNS","container loopback"],"removed":["probe container","probe network","probe volume"],"retained":"verified release image aliases"}),
    )
}
