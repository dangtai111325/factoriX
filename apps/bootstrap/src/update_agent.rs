//! Per-installation updater. The web application never gets access to Docker.
mod heartbeat;
mod refresh_journal;
pub mod maintenance;
use crate::{apply_update, docker::Docker, lifecycle, registry::{self, Installation, Registry}, release_channel::{self, Channel}};
use anyhow::{ensure, Context, Result};
use jiff::Timestamp;
use rand::RngCore;
use reqwest::{blocking::Client, redirect::Policy};
use ring::hmac;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{fs, io::Read, path::Path, process::{Command,Stdio}, thread, time::{Duration,Instant}};
use uuid::Uuid;

const PUBLIC_BASE: &str = "https://dangtai111325.github.io/factoriX/ota/";
const TEST_BASE: &str = "http://127.0.0.1:18971/ota/";
const AGENT_PATH: &str = "/api/software-updates/agent/poll";
const STATE: &str = "update-status.json";
const ENABLED: &str = "update-agent.json";
const IPC_KEY: &str = "update-secret";

fn channel() -> Result<(Channel, &'static str)> {
    // Build-time selection only. Reject unknown channels instead of falling back to public.
    let selected = Channel::parse(include_str!("ota-channel.txt").trim())?;
    let base = match selected {
        Channel::Staging => TEST_BASE,
        Channel::Internal => PUBLIC_BASE,
    };
    Ok((selected, base))
}

pub fn provision(root: &Path) -> Result<()> {
    let mut bytes = [0u8; 32];
    rand::rngs::OsRng.try_fill_bytes(&mut bytes)?;
    let path = root.join(IPC_KEY);
    ensure!(!path.try_exists()?, "Update key already present");
    let control = root.join("update-control");
    fs::create_dir(&control)?;
    registry::write(&control.join("mode"), b"run\n")?;
    registry::write(&path,hex::encode(bytes).as_bytes())
}

fn key(root: &Path) -> Result<hmac::Key> {
    let p = root.join(IPC_KEY);
    registry::no_links(&p)?;
    let metadata = fs::metadata(&p)?;
    ensure!(metadata.is_file() && metadata.len()==64, "Invalid update key file");
    #[cfg(unix)] {
        use std::os::unix::fs::PermissionsExt;
        ensure!(metadata.permissions().mode() & 0o077 == 0, "Unsafe update key file permissions");
    }
    let bytes = fs::read(p)?;
    ensure!(bytes.len()==64 && bytes.iter().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()), "Invalid update key format");
    Ok(hmac::Key::new(hmac::HMAC_SHA256, &bytes))
}

#[derive(Debug, Deserialize)]
#[serde(tag="type", rename_all="snake_case", deny_unknown_fields)]
enum Operation {
    Check { operation_id: Uuid },
    Apply { operation_id: Uuid, release_id:String, plan_id:String, confirm_downtime:bool },
}
impl Operation {
    fn id(&self) -> Uuid {
        match self { Self::Check {operation_id} | Self::Apply { operation_id,.. } => *operation_id }
    }
}
#[derive(Deserialize)]
struct Reply { ok:bool, operation:Option<Operation> }

fn payload(direction:&str,id:Uuid,ts:i64,nonce:&str,body:&[u8]) -> Vec<u8> {
    let mut data = format!("factorix-software-update-poll-v1\n{direction}\n{id}\n{ts}\n{nonce}\n").into_bytes();
    data.extend_from_slice(body);
    data
}
fn verify_reply(key:&hmac::Key,id:Uuid,ts:i64,nonce:&str,body:&[u8],signature:&str) -> Result<Option<Operation>> {
    ensure!(Timestamp::now().as_second().abs_diff(ts) <= 300 && signature.len()==64, "Expired or invalid poll reply");
    hmac::verify(key,&payload("response",id,ts,nonce,body),&hex::decode(signature)?)
        .map_err(|_|anyhow::anyhow!("Invalid poll signature"))?;
    let reply:Reply=serde_json::from_slice(body)?;
    ensure!(reply.ok,"Poll did not succeed");
    Ok(reply.operation)
}
fn poll(client:&Client,i:&Installation,key:&hmac::Key,status:&Value) -> Result<Option<Operation>> {
    let id=i.plan.id;
    ensure!(i.plan.http_bind=="127.0.0.1", "Agent requires the local HTTP listener");
    let url=format!("http://127.0.0.1:{}{AGENT_PATH}",i.plan.http_port);
    let nonce=Uuid::new_v4().simple().to_string();
    let ts=Timestamp::now().as_second();
    let body=serde_json::to_vec(status)?;
    let sig=hmac::sign(key,&payload("request",id,ts,&nonce,&body));
    let resp=client.post(url).header("content-type","application/json")
        .header("x-factorix-update-instance",id.to_string())
        .header("x-factorix-update-timestamp",ts.to_string())
        .header("x-factorix-update-nonce",&nonce)
        .header("x-factorix-update-signature",hex::encode(sig.as_ref()))
        .body(body).send()?;
    ensure!(resp.status()==200,"Update service unavailable");
    let header=|name:&str|->Result<&str>{Ok(resp.headers().get(name).context("Missing response header")?.to_str()?)};
    ensure!(header("x-factorix-update-instance")?==id.to_string() && header("x-factorix-update-nonce")?==nonce, "Poll response mismatch");
    let response_ts:i64=header("x-factorix-update-timestamp")?.parse()?;
    let signature=header("x-factorix-update-signature")?.to_string();
    let mut bytes=Vec::new();
    resp.take(16385).read_to_end(&mut bytes)?;
    ensure!(bytes.len()<=16384,"Oversize poll response");
    verify_reply(key,id,response_ts,&nonce,&bytes,&signature)
}

fn identity(r:&Registry,id:Uuid) -> Result<Value> {
    let i=r.read(id)?;
    let m=lifecycle::manifest(&r.instance(id),&i)?;
    Ok(json!({"current_version":m.version,"current_commit":m.source_commit,"phase":"idle"}))
}

fn save(root:&Path,status:&mut Value,phase:&str) -> Result<()> {
    status["phase"]=json!(phase);
    status["updated_at"]=json!(Timestamp::now().to_string());
    registry::write_json(&root.join(STATE),status)?;
    // No command, header, secret, user data, or raw upstream body goes into diagnostics.
    let path=root.join("update.log");
    let mut log=if path.try_exists()? {
        registry::no_links(&path)?;
        if fs::metadata(&path)?.len() < 128*1024 {fs::read_to_string(&path)?} else {String::new()}
    } else {String::new()};
    log.push_str(&format!("{} {} {} {} {}\n",status["updated_at"],status["current_version"],status["operation_id"],phase,status["error"]));
    registry::write(&path,log.as_bytes())
}

fn authorized(status:&Value,release_id:&str,plan_id:&str,confirmed:bool) -> bool {
    confirmed && !release_id.is_empty() && !plan_id.is_empty() && status["phase"]=="available"
        && status["plan_id"]==plan_id && status["release_id"]==release_id
}

fn save_check(root: &Path, status: &mut Value, target: &Value) -> Result<()> {
    if target["up_to_date"] == true {
        return save(root, status, "up_to_date");
    }
    for field in ["release_id", "plan_id", "release_notes"] {
        status[field] = target[field].clone();
    }
    status["target_version"] = target["release_version"].clone();
    ensure!(
        status["plan_id"].is_string()
            && status["release_id"].is_string()
            && status["target_version"].is_string(),
        "Invalid release plan"
    );
    save(root, status, "available")
}

fn with_progress<T>(
    client: &Client, installation: &Installation, key: &hmac::Key, status: &Value,
    work: impl FnOnce() -> Result<T>,
) -> Result<T> {
    heartbeat::while_busy(
        || {
            // Send the same operation id and last progress timestamp with a fresh
            // authenticated poll. Only the main loop can dispatch new commands.
            let _ = poll(client, installation, key, status);
        },
        work,
    )
}

fn execute(client:&Client,i:&Installation,r:&Registry,key:&hmac::Key,op:Operation,status:&mut Value) -> Result<()> {
    let id=i.plan.id;
    let root=r.instance(id);
    if status["operation_id"]==op.id().to_string() || status["phase"]=="manual_recovery_required" {return Ok(())}
    let (channel,base)=channel()?;
    let previous = status.clone();
    *status=identity(r,id)?;
    status["operation_id"]=json!(op.id());
    let progress=|s:&mut Value,step:&str| -> Result<()> {
        save(&root,s,step)?;
        // A lost acknowledgement does not undo the journalled operation.
        let _=poll(client,i,key,s);
        Ok(())
    };
    match op {
        Operation::Check{..}=>{
            progress(status,"checking")?;
            let target = with_progress(client, i, key, status, || {
                release_channel::check_verified_update(&Docker::local()?, r, id, channel, base)
            })?;
            save_check(&root,status,&target)
        }
        Operation::Apply{release_id,plan_id,confirm_downtime,..}=>{
            ensure!(authorized(&previous,&release_id,&plan_id,confirm_downtime),"Update request does not match the displayed release");
            status["target_version"]=previous["target_version"].clone();
            ensure!(fs2::available_space(&root)? >= 512 * 1024 * 1024, "Insufficient free space for update state");
            progress(status,"downloading")?;
            let (d, target) = with_progress(client, i, key, status, || {
                let d = Docker::local()?;
                let target = release_channel::stage_verified_update_app(&d,r,id,channel,base,&plan_id,&release_id)?;
                Ok((d, target))
            })?;
            progress(status,"verifying")?;
            ensure!(target["release_version"]==status["target_version"],"Target changed during download");
            ensure!(fs2::available_space(&root)? >= 128 * 1024 * 1024, "Insufficient free space to journal the update");
            progress(status,"applying")?;
            let outcome = with_progress(client, i, key, status, || apply_update::apply(&d,r,id,&target))?;
            let active=identity(r,id)?;
            status["current_version"]=active["current_version"].clone();
            status["current_commit"]=active["current_commit"].clone();
            if active["current_version"]==target["release_version"] && active["current_commit"]==target["source_commit"] {
                save(&root,status,"committed")
            } else {
                ensure!(active["current_version"]==previous["current_version"] && outcome["rolled_back"]==true,"MANUAL_RECOVERY_REQUIRED");
                save(&root,status,"rolled_back")
            }
        }
    }
}

fn agent_lock(id:Uuid) -> String {format!("agent-{id}")}

fn configured() -> Result<bool> {
    Ok(release_channel::trust_anchor_status()?["configured"] == true)
}

fn recovery_phase(outcome: &Value) -> Result<&'static str> {
    match outcome["state"].as_str() {
        Some("COMMITTED") => Ok("committed"),
        Some("ROLLED_BACK") => Ok("rolled_back"),
        Some("CANCELED") => Ok("failed"),
        _ => anyhow::bail!("Unrecognized update reconciliation outcome"),
    }
}

fn recover_status(d: &Docker, r: &Registry, id: Uuid) -> Result<Value> {
    let root = r.instance(id);
    let saved: Value = if root.join(STATE).try_exists()? {
        registry::read_json(&root.join(STATE))?
    } else {
        Value::Null
    };
    if root.join(registry::UPDATE_JOURNAL_FILE).try_exists()? {
        let result = apply_update::reconcile_instance(d, r, id);
        let mut active = identity(r, id)?;
        active["operation_id"] = saved["operation_id"].clone();
        let phase = match result.as_ref().ok().and_then(|out| recovery_phase(out).ok()) {
            Some("committed") => "committed",
            Some("rolled_back") => {
                active["error"] = json!("The interrupted update was rolled back. The previous version is running.");
                "rolled_back"
            }
            Some("failed") => {
                active["error"] = json!("The interrupted update was canceled. Check for updates again.");
                "failed"
            }
            _ => {
                active["error"] = json!("Cannot safely reconcile the last update. Open Manager.");
                "manual_recovery_required"
            }
        };
        save(&root, &mut active, phase)?;
        return Ok(active);
    }
    let mut active = identity(r, id)?;
    active["operation_id"] = saved["operation_id"].clone();
    if saved["current_commit"] == active["current_commit"]
        && matches!(saved["phase"].as_str(), Some("rolled_back" | "committed" | "manual_recovery_required" | "failed"))
    {
        return Ok(saved);
    }
    Ok(active)
}

pub fn run(id:Uuid) -> Result<()> {
    ensure!(configured()?, "Software updates are disabled in this build");
    let r=Registry::open()?;
    let root=r.instance(id);
    let registration:Value=registry::read_json(&root.join("update-registration.json"))?;
    let exe=std::env::current_exe()?;
    ensure!(registration["instance"]==id.to_string() && exe.canonicalize()?==binary(&root).canonicalize()? && registration["sha256"]==crate::verification::hash(&exe)?, "Wrong instance Agent");
    let _agent=r.lock(&agent_lock(id))?;
    let i=r.read(id)?;
    ensure!(apply_update::agent_manifest(&root, &i)?.capabilities.ota, "Software updates are disabled for this installation");
    let key=key(&root)?;
    let client=Client::builder().no_proxy().redirect(Policy::none()).timeout(Duration::from_secs(4)).build()?;
    let mut status=json!({"current_version":i.release_version,"current_commit":"unknown","phase":"idle"});
    let mut startup=true;
    let mut check_maintenance=true;
    let mut next_enrollment=Instant::now();
    while root.join(ENABLED).is_file() {
        if startup {
            let Ok(d)=Docker::local() else {thread::sleep(Duration::from_secs(3));continue};
            status = recover_status(&d, &r, id)?;
            if check_maintenance {
                refresh_journal::startup(&root, id, registration["sha256"].as_str().unwrap_or_default(), || {
                    let mut checking = status.clone();
                    checking["phase"] = json!("checking");
                    checking["updated_at"] = json!(Timestamp::now().to_string());
                    // Connectivity only. A returned operation is still pending and
                    // may only be dispatched by the regular loop after commit.
                    poll(&client, &i, &key, &checking).map(|_| ())
                })?;
                check_maintenance = false;
            }
            startup=false;
        }
        let reported = status.clone();
        let response = poll(&client,&i,&key,&status);
        if matches!(response, Ok(None)) && status["phase"]=="idle" && Instant::now()>=next_enrollment
            && !release_channel::verified_update_baseline_path(&r,id).try_exists()? {
            // Install can precede publication. An absent pointer is not permission to apply.
            next_enrollment=Instant::now()+Duration::from_secs(300);
            let (ch,base)=channel()?;
            let mut enrolling = status.clone();
            enrolling["phase"] = json!("checking");
            enrolling["updated_at"] = json!(Timestamp::now().to_string());
            if let Ok(target) = with_progress(&client, &i, &key, &enrolling, || {
                release_channel::check_verified_update(&Docker::local()?, &r, id, ch, base)
            }) {
                save_check(&root, &mut status, &target)?;
            }
            continue;
        }
        if let Ok(Some(op))=response {
            if let Err(err)=execute(&client,&i,&r,&key,op,&mut status) {
                let manual=err.chain().any(|cause| cause.to_string().contains("MANUAL_RECOVERY_REQUIRED"));
                // A durable transaction must be reconciled before accepting any
                // other operation. Never report the old version after commit intent.
                if root.join(registry::UPDATE_JOURNAL_FILE).try_exists()? {
                    startup = true;
                    continue;
                }
                let rollback=err.to_string().contains("ROLLED_BACK");
                let message = if manual {
                    "Unsafe to continue. Open Manager for recovery."
                } else if rollback {
                    "Update failed. The previous version has been restored."
                } else if err.to_string() == "Application update preflight failed" {
                    "Preflight failed before restart. Verify the installation, storage and network in Manager. Check that the host Agent supports this upgrade."
                } else {
                    match status["phase"].as_str() {
                        Some("checking") => "Could not verify the release. Check connectivity, channel and expiry, then retry.",
                        Some("downloading" | "verifying") => "Download or verification failed. Check network and disk space. Retry Check.",
                        _ => "Could not complete the update. Check Manager and retry Check.",
                    }
                };
                status["error"] = json!(message);
                save(&root,&mut status,if manual {"manual_recovery_required"}else if rollback {"rolled_back"}else{"failed"})?;
            }
        }
        // Report transitions immediately. Unchanged status needs fewer durable
        // nonce writes, while remaining well inside the 30 second online window.
        if status == reported {
            heartbeat::idle_wait(&root.join(ENABLED));
        }
    }
    Ok(())
}

// Keep the exact Agent executable for this instance. A staging installation must never
// accidentally reuse the global Manager binary pinned to a different trust root.
fn binary(root:&Path) -> std::path::PathBuf {
    root.join(if cfg!(windows) {"update-agent.exe"} else {"update-agent"})
}

#[cfg(windows)]
mod agent_handles {
    use std::{ffi::c_void, io};

    type Handle = *mut c_void;
    const INHERIT: u32 = 1;

    #[link(name = "kernel32")]
    extern "system" {
        fn GetStdHandle(kind: u32) -> Handle;
        fn GetHandleInformation(handle: Handle, flags: *mut u32) -> i32;
        fn SetHandleInformation(handle: Handle, mask: u32, flags: u32) -> i32;
    }

    fn flags(handle: Handle) -> io::Result<u32> {
        let mut flags = 0;
        if unsafe { GetHandleInformation(handle, &mut flags) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(flags)
    }

    fn set_inherit(handle: Handle, value: u32) -> io::Result<()> {
        if unsafe { SetHandleInformation(handle, INHERIT, value) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    fn prevent_inherit(handle: Handle) -> io::Result<()> {
        if !handle.is_null() && handle as isize != -1 && flags(handle)? & INHERIT != 0 {
            set_inherit(handle, 0)?;
        }
        Ok(())
    }

    pub fn detach_launcher_streams() -> io::Result<()> {
        // stdio redirection alone does not prevent the child from retaining the
        // launcher's original inheritable handles, e.g. a parent's capture pipes.
        for kind in [-10_i32, -11, -12] {
            prevent_inherit(unsafe { GetStdHandle(kind as u32) })?;
        }
        Ok(())
    }

    #[test]
    fn only_clears_inherit_flag_and_leaves_handle_open() {
        use std::os::windows::io::AsRawHandle;

        let file = tempfile::tempfile().unwrap();
        let handle = file.as_raw_handle();
        set_inherit(handle, INHERIT).unwrap();
        let before = flags(handle).unwrap();
        assert_ne!(before & INHERIT, 0);
        prevent_inherit(handle).unwrap();
        prevent_inherit(handle).unwrap();
        assert_eq!(flags(handle).unwrap(), before & !INHERIT);
        file.metadata().unwrap();
    }
}

fn agent_running(registry: &Registry, id: Uuid) -> Result<bool> {
    match registry.lock(&agent_lock(id)) {
        Ok(_) => Ok(false),
        Err(error) if error.chain().filter_map(|e| e.downcast_ref::<std::io::Error>())
            .any(|e| e.raw_os_error() == fs2::lock_contended_error().raw_os_error()) => Ok(true),
        Err(error) => Err(error),
    }
}

pub fn register(root:&Path,i:&Installation) -> Result<()> {
    if let Some(tx) = refresh_journal::read(root, i.plan.id)? {
        tx.verify_selected(root)?;
    }
    start_agent(root, i)
}

fn start_agent(root:&Path,i:&Installation) -> Result<()> {
    if !configured()? || !root.join(IPC_KEY).is_file() || !apply_update::agent_manifest(root, i)?.capabilities.ota {
        return Ok(());
    }
    let path=binary(root);
    let marker=root.join(ENABLED);
    let id=i.plan.id;
    if path.try_exists()? {
        registry::no_links(&path)?;
        let registration:Value=registry::read_json(&root.join("update-registration.json"))?;
        ensure!(registration["instance"]==id.to_string() && registration["sha256"]==crate::verification::hash(&path)?,"Unknown installed Agent binary");
    } else {
        let current=std::env::current_exe()?;
        registry::no_links(&current)?;
        ensure!(fs::metadata(&current)?.len()<=64*1024*1024,"Oversized Agent executable");
        let hash=crate::verification::hash(&current)?;
        registry::write_json(&root.join("update-registration.json"),&json!({"instance":id,"sha256":hash}))?;
        registry::write(&path,&fs::read(current)?)?;
        #[cfg(unix)] {use std::os::unix::fs::PermissionsExt; fs::set_permissions(&path,fs::Permissions::from_mode(0o700))?;}
        ensure!(hash==crate::verification::hash(&path)?,"Agent copy failed verification");
    }
    let registry=Registry::open()?;
    if marker.is_file() && agent_running(&registry, id)? {return Ok(())}
    registry::write_json(&marker,&json!({"instance":id}))?;
    let mut command=Command::new(&path);
    command.arg("agent").arg("--instance").arg(id.to_string())
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    #[cfg(unix)] {use std::os::unix::process::CommandExt; command.process_group(0);}
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        agent_handles::detach_launcher_streams().context("Could not isolate launcher handles from Agent")?;
        command.creation_flags(0x08000000);
    }
    let mut child=command.spawn().context("Could not launch the update Agent")?;
    let start=Instant::now();
    loop {
        ensure!(child.try_wait()?.is_none(), "Update Agent exited during startup; retry Start in Manager");
        if agent_running(&registry, id)? {break}
        ensure!(start.elapsed()<Duration::from_secs(12), "Update Agent startup timeout");
        thread::sleep(Duration::from_millis(80));
    }
    thread::spawn(move || { let _=child.wait(); });
    Ok(())
}

pub fn unregister(id:Uuid,root:&Path,delete_data:bool) -> Result<()> {
    maintenance::ensure_settled(root, id)?;
    stop_agent(id, root, delete_data)
}

fn stop_agent(id:Uuid,root:&Path,delete_data:bool) -> Result<()> {
    let r=Registry::open()?;
    ensure!(r.instance(id)==root,"Wrong managed directory");
    let marker=root.join(ENABLED);
    if marker.try_exists()? {
        let state:Value=registry::read_json(&marker)?;
        ensure!(state["instance"]==id.to_string(),"Unexpected Agent registration");
        fs::remove_file(&marker)?;
    }
    let start=Instant::now();
    let _lock=loop {
        if let Ok(lock)=r.lock(&agent_lock(id)) {break lock}
        ensure!(start.elapsed()<Duration::from_secs(12),"Agent busy; retry uninstall when the active check finishes");
        thread::sleep(Duration::from_millis(120));
    };
    if delete_data {
        let path=binary(root);
        if path.try_exists()? {
            let info:Value=registry::read_json(&root.join("update-registration.json"))?;
            registry::no_links(&path)?;
            ensure!(info["instance"]==id.to_string() && info["sha256"]==crate::verification::hash(&path)?,"Unrecognized Agent; preserving file");
            fs::remove_file(path)?;
        }
        refresh_journal::remove(root, id)?;
        release_channel::remove_update_state(root)?;
        for name in [STATE,"update.log","update-registration.json"] {
            let p=root.join(name);
            if p.try_exists()? {registry::no_links(&p)?;fs::remove_file(p)?;}
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn agent_lock_contention_is_distinct_from_a_filesystem_error() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let registry = Registry { root: dir.path().to_path_buf() };
        let id = Uuid::new_v4();
        assert!(agent_running(&registry, id).is_err());
        fs::create_dir(dir.path().join("locks"))?;
        assert!(!agent_running(&registry, id)?);
        let guard = registry.lock(&agent_lock(id))?;
        assert!(agent_running(&registry, id)?);
        drop(guard);
        assert!(!agent_running(&registry, id)?);
        Ok(())
    }

    #[test]
    fn recovered_outcomes_are_terminal_and_do_not_replay_the_operation() {
        for (outcome, phase) in [
            ("COMMITTED", "committed"),
            ("ROLLED_BACK", "rolled_back"),
            ("CANCELED", "failed"),
        ] {
            assert_eq!(recovery_phase(&json!({"state": outcome})).unwrap(), phase);
        }
        assert!(recovery_phase(&json!({"state": "UNKNOWN"})).is_err());
    }

    #[test]
    fn confirmation_binds_the_exact_displayed_plan() {
        let status=json!({"phase":"available","release_id":"1.0.0-rc.2","plan_id":"plan-a"});
        assert!(authorized(&status,"1.0.0-rc.2","plan-a",true));
        assert!(!authorized(&status,"1.0.0-rc.2","plan-b",true));
        assert!(!authorized(&status,"1.0.0-rc.2","plan-a",false));
        assert!(!authorized(&status,"1.0.0-rc.1","plan-a",true));
    }
    #[test]
    fn signed_poll_is_bound_to_request_direction_instance_nonce_and_time() {
        let k=hmac::Key::new(hmac::HMAC_SHA256,&[0x51;64]);
        let id=Uuid::new_v4();
        let ts=Timestamp::now().as_second();
        let bytes=br#"{"ok":true,"operation":null}"#;
        let signature=|direction:&str,time:i64| hex::encode(hmac::sign(&k,&payload(direction,id,time,"a",bytes)).as_ref());
        let good=signature("response",ts);
        assert!(verify_reply(&k,id,ts,"a",bytes,&good).unwrap().is_none());
        assert!(verify_reply(&k,id,ts,"b",bytes,&good).is_err());
        assert!(verify_reply(&k,Uuid::new_v4(),ts,"a",bytes,&good).is_err());
        assert!(verify_reply(&k,id,ts,"a",bytes,&signature("request",ts)).is_err());
        assert!(verify_reply(&k,id,ts-301,"a",bytes,&signature("response",ts-301)).is_err());
        assert!(verify_reply(&k,id,ts,"a",b"{}",&good).is_err());
    }
    #[test]
    fn rejects_commands_with_additional_parameters() {
        let op=json!({"type":"apply","operation_id":Uuid::new_v4(),"release_id":"1.0.1","plan_id":"test","confirm_downtime":true,"url":"https://example.invalid/"});
        assert!(serde_json::from_value::<Operation>(op).is_err());
    }
}
