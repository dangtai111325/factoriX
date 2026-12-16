use anyhow::{anyhow, bail, ensure, Context, Result};
use serde_json::Value;
use std::{
    ffi::OsString,
    io::{Read, Write},
    path::Path,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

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
            let _ = child.kill();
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
        a.extend(args.iter().map(OsString::from));
        self.run_os(&a, input, seconds)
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
