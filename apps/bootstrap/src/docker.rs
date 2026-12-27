use anyhow::{anyhow, bail, ensure, Context, Result};
use serde_json::Value;
use std::{
    ffi::OsString,
    io::{Read, Write},
    net::Ipv4Addr,
    path::Path,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

/// Optional site bridge for the application alone. This is installation state,
/// covered by the environment digest, never a path to an arbitrary override.
#[derive(Debug, PartialEq)]
pub(crate) struct SiteBridge {
    pub name: String,
    pub id: String,
    pub alias: String,
    pub ot_endpoints: Option<String>,
}

#[derive(Debug, PartialEq)]
pub(crate) struct SiteOverlay {
    pub bridge: SiteBridge,
    pub local_relay: Option<Ipv4Addr>,
}

impl SiteOverlay {
    fn parse(env: &std::collections::BTreeMap<String, String>) -> Result<Option<Self>> {
        let keys = ["FX_SITE_NETWORK", "FX_SITE_NETWORK_ID", "FX_SITE_ALIAS"];
        let endpoints = env.get("FX_SITE_OT_ENDPOINTS");
        let relay = env.get("FX_SITE_LOCAL_RELAY");
        if relay.is_none() && endpoints.is_none() && !keys.iter().any(|k| env.contains_key(*k)) {
            return Ok(None);
        }
        let [Some(name), Some(id), Some(alias)] = keys.map(|k| env.get(k)) else {
            bail!("Incomplete site bridge binding");
        };
        for value in [name, alias] {
            ensure!((1..=63).contains(&value.len())
                && value.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
                && !value.starts_with('-') && !value.ends_with('-')
                && !matches!(value.as_str(), "host" | "none" | "bridge" | "postgres" | "rabbitmq" | "tdengine"),
                "Invalid site bridge name or application alias");
        }
        ensure!(id.len() == 64 && id.bytes().all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f')),
            "Invalid site bridge identity");
        if let Some(value) = endpoints {
            ensure!(value.len() <= 4096, "Oversized site endpoint list");
            for item in value.split(',') {
                let (host, port) = item.split_once(':').context("Expected a site alias and port")?;
                ensure!((1..=63).contains(&host.len())
                    && host.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
                    && !host.starts_with('-') && !host.ends_with('-')
                    && host.bytes().any(|b| b.is_ascii_lowercase())
                    && !matches!(host, "localhost" | "postgres" | "rabbitmq" | "tdengine" | "app")
                    && host != alias && port.bytes().all(|b| b.is_ascii_digit())
                    && port.parse::<u16>().is_ok_and(|p| p > 0 && p.to_string() == port),
                    "Invalid site alias or port");
            }
        }
        let local_relay = if let Some(value) = relay {
            ensure!(
                ["FX_HTTP_BIND", "FX_HTTPS_BIND"].iter().all(|key|
                    env.get(*key).map(String::as_str) == Some("127.0.0.1")),
                "Site relay requires both listeners to bind to 127.0.0.1"
            );
            let address: Ipv4Addr = value.parse().context("Invalid site relay IPv4 address")?;
            ensure!(address.is_private(), "Site relay must be an RFC1918 IPv4 address");
            Some(address)
        } else {
            None
        };
        Ok(Some(Self {
            bridge: SiteBridge {
                name: name.clone(), id: id.clone(), alias: alias.clone(), ot_endpoints: endpoints.cloned(),
            },
            local_relay,
        }))
    }

    fn verify_gateway(&self, network: &Value, name: &str, instance: &str) -> Result<()> {
        let Some(relay) = self.local_relay else { return Ok(()) };
        ensure!(
            network["Name"] == name && network["Driver"] == "bridge" && network["Scope"] == "local"
                && network["Labels"]["com.factorix.managed"] == "true"
                && network["Labels"]["com.factorix.instance-id"] == instance,
            "Site relay requires the installation's managed local bridge"
        );
        let configs = network["IPAM"]["Config"].as_array().context("Missing managed bridge IPAM")?;
        ensure!(
            configs.len() == 1 && configs[0]["Gateway"] == relay.to_string(),
            "Site relay differs from the managed bridge gateway"
        );
        Ok(())
    }

    fn overlay(&self) -> Result<Vec<u8>> {
        let mut overlay = serde_json::json!({
            "services": {"app": {"networks": {
                "factorix-net": null, "site-bridge": {"aliases": [&self.bridge.alias]}
            }}},
            "networks": {"site-bridge": {"external": true, "name": &self.bridge.name}}
        });
        if let Some(value) = &self.bridge.ot_endpoints {
            overlay["services"]["app"]["environment"]["FACTORIX_OT_ALLOWLIST"] = Value::from(value.as_str());
        }
        if let Some(relay) = self.local_relay {
            overlay["services"]["app"]["environment"]["FACTORIX_INTEGRATION_LOOPBACK_RELAYS"] =
                Value::from(relay.to_string());
        }
        Ok(serde_json::to_vec(&overlay)?)
    }
}

#[derive(Debug)]
pub struct Output {
    pub success: bool,
    pub stdout: Vec<u8>,
}

pub trait DockerRunner {
    fn invoke(&self, args: &[OsString], input: Option<&[u8]>, timeout: Duration) -> Result<Output>;
}

#[derive(Clone)]
pub struct Docker {
    pub context: String,
    pub id: String,
    #[cfg(test)]
    mock: Option<std::sync::Arc<dyn DockerRunner + Send + Sync>>,
}

#[cfg(windows)]
mod windows_job;

pub fn process(mut command: Command, input: Option<&[u8]>, timeout: Duration) -> Result<Output> {
    let mut child = command
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .stdin(if input.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .spawn()
        .context("Could not start required command")?;
    #[cfg(windows)]
    let job = windows_job::CommandJob::attach(&child);
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| anyhow!("Missing process output"))?;
    let reader = thread::spawn(move || {
        let mut data = Vec::new();
        stdout.take(32 * 1024 * 1024 + 1).read_to_end(&mut data)?;
        Ok::<_, std::io::Error>(data)
    });
    let writer = child.stdin.take().map(|mut stdin| {
        let input = input.unwrap_or_default().to_vec();
        thread::spawn(move || stdin.write_all(&input))
    });
    let start = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if start.elapsed() >= timeout {
            // docker.exe delegates Compose to a child process on Windows.
            #[cfg(windows)]
            let stopped = job.as_ref().is_some_and(windows_job::CommandJob::terminate);
            #[cfg(not(windows))]
            let stopped = false;
            if !stopped {
                let _ = child.kill();
            }
            let _ = child.wait();
            bail!("Command timed out; any Docker-side operation must be reconciled");
        }
        thread::sleep(Duration::from_millis(25));
    };
    let stdout = reader
        .join()
        .map_err(|_| anyhow!("Could not collect command output"))??;
    if let Some(writer) = writer {
        let _ = writer.join();
    }
    ensure!(
        stdout.len() <= 32 * 1024 * 1024,
        "Command output exceeded limit"
    );
    Ok(Output {
        success: status.success(),
        stdout,
    })
}

fn command(context: Option<&str>) -> Result<Command> {
    // Do not redirect a caller to another daemon behind their back.
    ensure!(
        std::env::var_os("DOCKER_HOST").is_none(),
        "Unset DOCKER_HOST and select a local Docker context explicitly"
    );
    let mut c = Command::new("docker");
    for (key, _) in std::env::vars_os() {
        let k = key.to_string_lossy().to_ascii_uppercase();
        if k.starts_with("COMPOSE_")
            || k.starts_with("FX_")
            || k.starts_with("FACTORIX_")
            || k.starts_with("POSTGRES_")
            || k.starts_with("TAOS_")
        {
            c.env_remove(key);
        }
    }
    if let Some(context) = context {
        c.env_remove("DOCKER_CONTEXT").args(["--context", context]);
    }
    Ok(c)
}

fn checked(out: Output, what: &str) -> Result<Vec<u8>> {
    ensure!(
        out.success,
        "Docker {what} failed (raw diagnostic output withheld to protect configuration)"
    );
    Ok(out.stdout)
}

impl Docker {
    pub fn local() -> Result<Self> {
        let mut cmd = command(None)?;
        cmd.args(["context", "show"]);
        let context = String::from_utf8(checked(
            process(cmd, None, Duration::from_secs(12))?,
            "context show",
        )?)?
        .trim()
        .to_owned();
        ensure!(
            !context.is_empty()
                && context
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b)),
            "Unexpected Docker context name"
        );
        let mut cmd = command(None)?;
        cmd.args([
            "context",
            "inspect",
            &context,
            "--format",
            "{{.Endpoints.docker.Host}}",
        ]);
        let endpoint = String::from_utf8(checked(
            process(cmd, None, Duration::from_secs(12))?,
            "context inspect",
        )?)?;
        let endpoint = endpoint.trim();
        let local = if cfg!(windows) {
            matches!(
                endpoint,
                "npipe:////./pipe/docker_engine" | "npipe:////./pipe/dockerDesktopLinuxEngine"
            )
        } else {
            endpoint.starts_with("unix:///")
                && (endpoint.ends_with("/docker.sock") || endpoint.ends_with("/docker-engine.sock"))
        };
        ensure!(
            local,
            "Docker context is not a supported local Linux daemon"
        );
        let mut docker = Self {
            context,
            id: String::new(),
            #[cfg(test)]
            mock: None,
        };
        let info: Value = docker.json(&["info", "--format", "{{json .}}"])?;
        ensure!(
            info["OSType"] == "linux"
                && matches!(info["Architecture"].as_str(), Some("x86_64" | "amd64")),
            "Docker must run linux/amd64 containers"
        );
        docker.id = info["ID"]
            .as_str()
            .filter(|id| !id.is_empty())
            .ok_or_else(|| anyhow!("Docker reported no daemon identity"))?
            .to_string();
        Ok(docker)
    }

    pub fn check_identity(&self) -> Result<()> {
        ensure!(
            self.text(&["info", "--format", "{{.ID}}"])? == self.id,
            "Docker daemon identity changed; no mutation was attempted"
        );
        Ok(())
    }
    pub fn inspect_image(&self, reference: &str) -> Result<Option<Value>> {
        let args = [
            "image",
            "inspect",
            "--platform",
            "linux/amd64",
            "--format",
            "{{json .}}",
            reference,
        ];
        let o = self.invoke(
            &args.iter().map(OsString::from).collect::<Vec<_>>(),
            None,
            Duration::from_secs(30),
        )?;
        if !o.success {
            return Ok(None);
        }
        let text = String::from_utf8(checked(o, "image inspect")?)?;
        Ok(Some(
            serde_json::from_str(text.trim())
                .context("Docker image inspection output is malformed")?,
        ))
    }
    pub fn text(&self, args: &[&str]) -> Result<String> {
        let o = self.invoke(
            &args.iter().map(OsString::from).collect::<Vec<_>>(),
            None,
            Duration::from_secs(30),
        )?;
        Ok(
            String::from_utf8(checked(o, args.first().copied().unwrap_or("command"))?)?
                .trim()
                .to_string(),
        )
    }
    pub fn json(&self, args: &[&str]) -> Result<Value> {
        Ok(serde_json::from_str(&self.text(args)?)?)
    }
    pub fn run(&self, args: &[&str], input: Option<&[u8]>, seconds: u64) -> Result<String> {
        self.run_os(
            &args.iter().map(OsString::from).collect::<Vec<_>>(),
            input,
            seconds,
        )
    }
    pub fn run_os(&self, args: &[OsString], input: Option<&[u8]>, seconds: u64) -> Result<String> {
        let bytes = checked(
            self.invoke(args, input, Duration::from_secs(seconds))?,
            "operation",
        )?;
        Ok(String::from_utf8_lossy(&bytes).trim().to_string())
    }
    pub(crate) fn site_bridge(&self, root: &Path, project: &str) -> Result<Option<SiteBridge>> {
        Ok(self.site_overlay(root, project, None)?.map(|site| site.bridge))
    }

    pub(crate) fn site_overlay(
        &self, root: &Path, project: &str, inspected_network: Option<&Value>,
    ) -> Result<Option<SiteOverlay>> {
        let env = crate::verification::deployment_env(root)?;
        let Some(site) = SiteOverlay::parse(&env)? else { return Ok(None) };
        let managed = format!("{project}-net");
        ensure!(site.bridge.name != managed, "Site bridge must be separate");
        let identity = self.text(&[
            "network", "inspect", "--format", "{{.Id}} {{.Driver}} {{.Scope}}", &site.bridge.name,
        ])?;
        ensure!(identity == format!("{} bridge local", site.bridge.id), "Site bridge identity changed");
        if site.local_relay.is_some() {
            ensure!(env.get("FX_NETWORK_NAME") == Some(&managed), "Managed network name changed");
            let instance = env.get("FX_INSTANCE_ID").filter(|id| !id.is_empty())
                .context("Missing installation ID")?;
            if let Some(network) = inspected_network {
                site.verify_gateway(network, &managed, instance)?;
            } else {
                let network = self.json(&["network", "inspect", "--format", "{{json .}}", &managed])?;
                site.verify_gateway(&network, &managed, instance)?;
            }
        }
        Ok(Some(site))
    }

    pub fn compose(
        &self,
        root: &Path,
        project: &str,
        args: &[&str],
        seconds: u64,
    ) -> Result<String> {
        self.compose_with_input(root, project, args, None, seconds)
    }
    pub fn compose_with_input(
        &self,
        root: &Path,
        project: &str,
        args: &[&str],
        input: Option<&[u8]>,
        seconds: u64,
    ) -> Result<String> {
        let mut a = vec![
            "compose".into(),
            "--project-directory".into(),
            root.as_os_str().into(),
            "--env-file".into(),
            root.join("installation.env").into_os_string(),
            "--project-name".into(),
            project.into(),
            "-f".into(),
            root.join("compose.yaml").into_os_string(),
        ];
        // One-shot maintenance jobs always use the private database network.
        let databases_only = args.iter().any(|s| matches!(*s, "postgres" | "rabbitmq" | "tdengine"))
            && !args.contains(&"app");
        let overlay = if input.is_none() && args.first() == Some(&"up") && !databases_only {
            self.site_overlay(root, project, None)?.map(|site| site.overlay()).transpose()?
        } else {
            None
        };
        if overlay.is_some() {
            a.extend([OsString::from("-f"), OsString::from("-")]);
        }
        a.extend(args.iter().map(OsString::from));
        self.run_os(&a, overlay.as_deref().or(input), seconds)
    }
    pub fn image_id(&self, alias: &str) -> Result<Option<String>> {
        let listing = self.text(&[
            "image",
            "ls",
            "--no-trunc",
            "--format",
            "{{.Repository}}:{{.Tag}} {{.ID}}",
            "--filter",
            &format!("reference={alias}"),
        ])?;
        Ok(listing
            .lines()
            .filter_map(|line| line.split_once(' '))
            .find(|(tag, _)| *tag == alias)
            .map(|(_, id)| id.to_string()))
    }
}

impl DockerRunner for Docker {
    fn invoke(&self, args: &[OsString], input: Option<&[u8]>, timeout: Duration) -> Result<Output> {
        #[cfg(test)]
        if let Some(mock) = &self.mock { return mock.invoke(args, input, timeout); }
        let mut c = command(Some(&self.context))?;
        c.args(args);
        process(c, input, timeout)
    }
}

#[cfg(test)]
impl Docker {
    pub(crate) fn with_mock(
        id: &str,
        runner: std::sync::Arc<dyn DockerRunner + Send + Sync>,
    ) -> Self {
        Self {
            context: "fixture".into(),
            id: id.into(),
            mock: Some(runner),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn site_bridge_is_explicit_and_app_only() -> Result<()> {
        let mut env = std::collections::BTreeMap::new();
        assert_eq!(SiteOverlay::parse(&env)?, None);
        env.insert("FX_SITE_NETWORK".into(), "site-lan".into());
        assert!(SiteOverlay::parse(&env).is_err());
        env.insert("FX_SITE_NETWORK_ID".into(), "a".repeat(64));
        env.insert("FX_SITE_ALIAS".into(), "acq-north".into());
        let site = SiteOverlay::parse(&env)?.unwrap();
        let doc: Value = serde_json::from_slice(&site.overlay()?)?;
        assert_eq!(doc["services"].as_object().unwrap().len(), 1);
        assert_eq!(doc["services"]["app"]["networks"]["site-bridge"]["aliases"][0], "acq-north");
        assert_eq!(doc["networks"]["site-bridge"]["external"], true);
        assert!(doc["services"]["app"].get("environment").is_none());
        let endpoints = "line-a:1102,line-b:5001";
        env.insert("FX_SITE_OT_ENDPOINTS".into(), endpoints.into());
        let doc: Value = serde_json::from_slice(&SiteOverlay::parse(&env)?.unwrap().overlay()?)?;
        assert_eq!(doc["services"]["app"]["environment"]["FACTORIX_OT_ALLOWLIST"], endpoints);
        for bad in ["", "line-a:0", "line-a:65536", "line-a:1,", "$host:22", "postgres:5432", "acq-north:22", "127.0.0.1:1"] {
            env.insert("FX_SITE_OT_ENDPOINTS".into(), bad.into());
            assert!(SiteOverlay::parse(&env).is_err());
        }
        env.remove("FX_SITE_OT_ENDPOINTS");
        for alias in ["postgres", "edge/other", "$VAR", "-invalid", ""] {
            env.insert("FX_SITE_ALIAS".into(), alias.into());
            assert!(SiteOverlay::parse(&env).is_err());
        }
        Ok(())
    }

    #[test]
    fn site_relay_requires_complete_binding_and_two_loopback_listeners() -> Result<()> {
        let mut env = std::collections::BTreeMap::from([
            ("FX_SITE_LOCAL_RELAY".into(), "10.90.1.1".into()),
            ("FX_HTTP_BIND".into(), "127.0.0.1".into()),
            ("FX_HTTPS_BIND".into(), "127.0.0.1".into()),
        ]);
        assert!(SiteOverlay::parse(&env).is_err());
        env.insert("FX_SITE_NETWORK".into(), "site-lan".into());
        env.insert("FX_SITE_NETWORK_ID".into(), "a".repeat(64));
        env.insert("FX_SITE_ALIAS".into(), "acq-north".into());
        env.insert("FX_SITE_OT_ENDPOINTS".into(), "line-a:1102".into());
        let doc: Value = serde_json::from_slice(&SiteOverlay::parse(&env)?.unwrap().overlay()?)?;
        assert_eq!(doc["services"], serde_json::json!({"app": {
            "environment": {
                "FACTORIX_OT_ALLOWLIST": "line-a:1102",
                "FACTORIX_INTEGRATION_LOOPBACK_RELAYS": "10.90.1.1"
            },
            "networks": {"factorix-net": null, "site-bridge": {"aliases": ["acq-north"]}}
        }}));
        for key in ["FX_HTTP_BIND", "FX_HTTPS_BIND"] {
            env.remove(key);
            assert!(SiteOverlay::parse(&env).is_err());
            for bad in ["0.0.0.0", "127.0.0.2", "localhost", "::1"] {
                env.insert(key.into(), bad.into());
                assert!(SiteOverlay::parse(&env).is_err());
            }
            env.insert(key.into(), "127.0.0.1".into());
        }
        for bad in ["", "localhost", "127.0.0.1", "100.64.0.1", "172.32.0.1", "8.8.8.8",
                    "::1", "10.90.1.1,10.90.1.2", "10.90.1.1:8080"] {
            env.insert("FX_SITE_LOCAL_RELAY".into(), bad.into());
            assert!(SiteOverlay::parse(&env).is_err());
        }
        Ok(())
    }

    #[test]
    fn site_relay_must_match_the_managed_local_bridge_gateway() -> Result<()> {
        let site = SiteOverlay {
            bridge: SiteBridge {
                name: "site-lan".into(), id: "a".repeat(64), alias: "acq-north".into(), ot_endpoints: None,
            },
            local_relay: Some("10.90.1.1".parse()?),
        };
        let network = serde_json::json!({
            "Name": "edge-net", "Driver": "bridge", "Scope": "local",
            "Labels": {"com.factorix.managed": "true", "com.factorix.instance-id": "fixture"},
            "IPAM": {"Config": [{"Gateway": "10.90.1.1"}]}
        });
        site.verify_gateway(&network, "edge-net", "fixture")?;
        assert!(site.verify_gateway(&network, "site-lan", "fixture").is_err());
        assert!(site.verify_gateway(&network, "edge-net", "other").is_err());
        for (key, value) in [("Scope", "global"), ("Driver", "overlay")] {
            let mut changed = network.clone();
            changed[key] = Value::from(value);
            assert!(site.verify_gateway(&changed, "edge-net", "fixture").is_err());
        }
        for configs in [
            serde_json::json!([]),
            serde_json::json!([{"Gateway": "10.90.2.1"}]),
            serde_json::json!([{"Gateway": "10.90.1.1"}, {"Gateway": "10.90.2.1"}]),
        ] {
            let mut changed = network.clone();
            changed["IPAM"]["Config"] = configs;
            assert!(site.verify_gateway(&changed, "edge-net", "fixture").is_err());
        }
        Ok(())
    }

    struct FakeDocker(&'static str);
    impl DockerRunner for FakeDocker {
        fn invoke(&self,args:&[OsString],input:Option<&[u8]>,_:Duration)->Result<Output>{
            assert_eq!(args, ["info", "--format", "{{.ID}}"]);
            assert!(input.is_none());
            Ok(Output{success:true,stdout:self.0.as_bytes().to_vec()})
        }
    }
    #[test]
    fn rejects_rebound_daemon() {
        let mut d=Docker{context:"fixture".into(),id:"stored-daemon".into(),mock:Some(std::sync::Arc::new(FakeDocker("other-daemon\n")))};
        assert!(d.check_identity().is_err());
        d.id="other-daemon".into();
        assert!(d.check_identity().is_ok());
    }
}
