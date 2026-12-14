//! Linux implementation of the host adapter.
//!
//! Facts are read from `/proc` and from the POSIX `df`/`ip` interfaces; nothing
//! here requires root, and nothing mutates the host beyond the managed
//! directory that `secure_dir` creates with mode `0700`.

use super::{DiskSpace, Interface, Memory, OsRelease};
use crate::docker::{process, Output};
use anyhow::{anyhow, bail, ensure, Context, Result};
use std::{
    collections::BTreeSet,
    fs,
    net::Ipv4Addr,
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

/// `$XDG_DATA_HOME/factorix`, falling back to `$HOME/.local/share/factorix`.
pub fn managed_root_path() -> Result<PathBuf> {
    root_from(
        std::env::var_os("XDG_DATA_HOME").map(PathBuf::from),
        std::env::var_os("HOME").map(PathBuf::from),
    )
}

/// Pure resolver so the layout can be tested without touching the real home.
pub(super) fn root_from(xdg_data_home: Option<PathBuf>, home: Option<PathBuf>) -> Result<PathBuf> {
    let base = match xdg_data_home {
        Some(dir) => {
            ensure!(
                dir.is_absolute(),
                "XDG_DATA_HOME must be an absolute path to be used"
            );
            dir
        }
        None => home
            .filter(|home| home.is_absolute())
            .ok_or_else(|| {
                anyhow!("Neither XDG_DATA_HOME nor an absolute HOME is set; cannot locate the managed directory")
            })?
            .join(".local/share"),
    };
    ensure!(base.is_absolute(), "Managed directory base must be absolute");
    Ok(base.join("factorix"))
}

/// Resolve and create the managed directory, restricted to the current user.
pub fn managed_root() -> Result<PathBuf> {
    let root = managed_root_path()?;
    secure_dir(&root)?;
    Ok(root)
}

/// Create a managed directory with mode `0700` (owner only).
///
/// Existing paths are verified to be real directories rather than symbolic
/// links and are tightened to `0700` in place; the operation is idempotent so
/// registry, journal and installation code can call it before every write.
pub fn secure_dir(path: &Path) -> Result<()> {
    ensure!(
        path.is_absolute(),
        "Managed directory must be an absolute path"
    );
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            ensure!(
                !meta.file_type().is_symlink(),
                "Managed directory path is a symbolic link"
            );
            ensure!(
                meta.is_dir(),
                "Managed path already exists and is not a directory"
            );
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            let mut builder = fs::DirBuilder::new();
            builder.recursive(true).mode(0o700);
            builder
                .create(path)
                .with_context(|| format!("Could not create {}", path.display()))?;
        }
        Err(error) => {
            return Err(error).with_context(|| format!("Could not inspect {}", path.display()));
        }
    }
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))
        .with_context(|| format!("Could not restrict permissions on {}", path.display()))?;
    Ok(())
}

/// Open a validated setup URL in the user's browser.
///
/// A headless host is an explicit error: the caller prints the URL instead of
/// claiming a browser was opened.
pub fn open_browser(url: &str) -> Result<()> {
    super::validate_url(url)?;
    let graphical =
        std::env::var_os("DISPLAY").is_some() || std::env::var_os("WAYLAND_DISPLAY").is_some();
    ensure!(
        graphical,
        "No graphical session was detected; open {url} manually"
    );
    let mut last_error = None;
    for (program, prefix) in [("xdg-open", Vec::new()), ("gio", vec!["open"])] {
        if find_executable(program).is_none() {
            continue;
        }
        let mut command = Command::new(program);
        command.args(prefix).arg(url);
        match invoke(command, 20) {
            Ok(output) if output.success => return Ok(()),
            Ok(_) => last_error = Some(format!("{program} reported a failure")),
            Err(error) => last_error = Some(error.to_string()),
        }
    }
    Err(anyhow!(
        "Could not start a browser{}; open {url} manually",
        last_error
            .map(|reason| format!(" ({reason})"))
            .unwrap_or_default()
    ))
}

/// Distribution facts from `/etc/os-release`.
pub fn os_version() -> Result<OsRelease> {
    let text = fs::read_to_string("/etc/os-release")
        .or_else(|_| fs::read_to_string("/usr/lib/os-release"))
        .context("Could not read the Linux distribution release file")?;
    let mut release = parse_os_release(&text);
    release.architecture = std::env::consts::ARCH.to_string();
    ensure!(
        !release.id.is_empty() && !release.pretty_name.is_empty(),
        "The distribution release file did not identify the host"
    );
    Ok(release)
}

pub(super) fn parse_os_release(text: &str) -> OsRelease {
    let mut release = OsRelease::default();
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with('#') {
            continue;
        }
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let value = value
            .trim()
            .trim_matches('"')
            .trim_matches('\'')
            .to_string();
        match key {
            "ID" => release.id = value.to_ascii_lowercase(),
            "VERSION_ID" => release.version_id = value,
            "PRETTY_NAME" => release.pretty_name = value,
            "NAME" if release.pretty_name.is_empty() => release.pretty_name = value,
            _ => {}
        }
    }
    release
}

/// Host memory from `/proc/meminfo` (bytes).
pub fn memory() -> Result<Memory> {
    let text = fs::read_to_string("/proc/meminfo").context("Could not read /proc/meminfo")?;
    let mut total = None;
    let mut available = None;
    let mut free = None;
    let mut swap = None;
    for line in text.lines() {
        let Some((key, rest)) = line.split_once(':') else {
            continue;
        };
        let mut parts = rest.split_whitespace();
        let Some(value) = parts.next().and_then(|value| value.parse::<u64>().ok()) else {
            continue;
        };
        let bytes = match parts.next() {
            Some("kB") => value.saturating_mul(1024),
            _ => value,
        };
        match key {
            "MemTotal" => total = Some(bytes),
            "MemAvailable" => available = Some(bytes),
            "MemFree" => free = Some(bytes),
            "SwapTotal" => swap = Some(bytes),
            _ => {}
        }
    }
    let total_bytes = total.ok_or_else(|| anyhow!("/proc/meminfo did not report MemTotal"))?;
    Ok(Memory {
        total_bytes,
        available_bytes: available.or(free).unwrap_or(0),
        swap_total_bytes: swap.unwrap_or(0),
    })
}

/// Capacity of the filesystem that holds `path`.
pub fn disk_space(path: &Path) -> Result<DiskSpace> {
    let row = df_row(&["-P", "-k"], path)?;
    Ok(DiskSpace {
        total_bytes: parse_capacity(&row, 1)?.saturating_mul(1024),
        free_bytes: parse_capacity(&row, 3)?.saturating_mul(1024),
    })
}

/// Filesystem type that holds `path` (`ext4`, `xfs`, `overlay`, ...).
pub fn filesystem_type(path: &Path) -> Result<String> {
    let row = df_row(&["-P", "-T"], path)?;
    let fields: Vec<&str> = row.split_whitespace().collect();
    ensure!(fields.len() >= 2, "df did not report a filesystem type");
    Ok(fields[1].to_ascii_lowercase())
}

/// Free inodes on the filesystem that holds `path`, when the filesystem has them.
pub fn inode_free(path: &Path) -> Result<Option<u64>> {
    let row = df_row(&["-P", "-i"], path)?;
    Ok(parse_capacity(&row, 3).ok())
}

/// A pending reboot marker left by the distribution's package manager.
pub fn pending_reboot() -> Result<Option<String>> {
    for marker in ["/run/reboot-required", "/var/run/reboot-required"] {
        if Path::new(marker).exists() {
            return Ok(Some(
                "A reboot is pending from the host package manager".to_string(),
            ));
        }
    }
    Ok(None)
}

/// Ports the host is currently listening on, from `/proc/net/tcp{,6}`.
pub fn tcp_listeners() -> Result<BTreeSet<u16>> {
    let mut ports = BTreeSet::new();
    let mut readable = false;
    for path in ["/proc/net/tcp", "/proc/net/tcp6"] {
        let Ok(text) = fs::read_to_string(path) else {
            continue;
        };
        readable = true;
        for line in text.lines().skip(1) {
            let fields: Vec<&str> = line.split_whitespace().collect();
            if fields.len() < 4 || fields[3] != "0A" {
                continue;
            }
            if let Some(port) = fields[1]
                .rsplit_once(':')
                .and_then(|(_, port)| u16::from_str_radix(port, 16).ok())
            {
                ports.insert(port);
            }
        }
    }
    ensure!(readable, "Could not read the kernel TCP listener table");
    Ok(ports)
}

/// Windows excluded port ranges have no Linux equivalent.
pub fn reserved_port_ranges() -> Result<Vec<(u16, u16)>> {
    Ok(Vec::new())
}

/// Connected host subnets from `/proc/net/route`, excluding the default route.
pub fn routes() -> Result<Vec<ipnet::Ipv4Net>> {
    let text = fs::read_to_string("/proc/net/route").context("Could not read /proc/net/route")?;
    let mut routes = Vec::new();
    for line in text.lines().skip(1) {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() < 8 {
            continue;
        }
        let flags = u16::from_str_radix(fields[3], 16).unwrap_or(0);
        if flags & 0x1 == 0 {
            continue;
        }
        let Some(destination) = parse_route_addr(fields[1]) else {
            continue;
        };
        let Some(mask) = parse_route_addr(fields[7]) else {
            continue;
        };
        if destination.is_unspecified() && mask.is_unspecified() {
            continue;
        }
        let prefix = u32::from(mask).count_ones();
        if prefix == 0 || prefix > 32 {
            continue;
        }
        if let Ok(net) = ipnet::Ipv4Net::new(destination, prefix as u8) {
            let net = net.trunc();
            if !routes.contains(&net) {
                routes.push(net);
            }
        }
    }
    Ok(routes)
}

/// Host interface addresses from `ip -o addr`. Address enumeration needs the
/// `ip` utility; when it is missing the caller gets an error instead of a
/// fabricated interface list.
pub fn interfaces() -> Result<Vec<Interface>> {
    if find_executable("ip").is_none() {
        bail!("The ip utility is required to enumerate host interfaces");
    }
    let mut command = Command::new("ip");
    command.args(["-4", "-o", "addr", "show"]);
    Ok(parse_ip_addr(&run(command, 10)?))
}

pub(super) fn parse_ip_addr(text: &str) -> Vec<Interface> {
    let mut interfaces = Vec::new();
    for line in text.lines() {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() < 4 || fields[2] != "inet" {
            continue;
        }
        let name = fields[1].split('@').next().unwrap_or(fields[1]).to_string();
        let Some((address, prefix)) = fields[3].split_once('/') else {
            continue;
        };
        let (Ok(ipv4), Ok(prefix)) = (address.parse::<Ipv4Addr>(), prefix.parse::<u8>()) else {
            continue;
        };
        interfaces.push(Interface {
            name,
            ipv4: Some(ipv4),
            prefix,
        });
    }
    interfaces
}

/// Best-effort firewall state. Full firewall state needs elevation, so only
/// facts a normal user can observe are reported.
pub fn firewall_state() -> Result<Option<String>> {
    if Path::new("/run/firewalld").exists() {
        return Ok(Some(
            "firewalld is running; Docker manages the rules for published ports".to_string(),
        ));
    }
    if let Ok(config) = fs::read_to_string("/etc/ufw/ufw.conf") {
        if config
            .lines()
            .any(|line| line.trim().eq_ignore_ascii_case("ENABLED=yes"))
        {
            return Ok(Some(
                "ufw is enabled; LAN access to published ports needs an explicit allow rule"
                    .to_string(),
            ));
        }
    }
    Ok(None)
}

/// Locate an executable on `PATH`.
pub fn find_executable(name: &str) -> Option<PathBuf> {
    if name.is_empty() || name.contains('/') {
        return None;
    }
    let path = std::env::var_os("PATH")?;
    for directory in std::env::split_paths(&path) {
        if !directory.is_absolute() {
            continue;
        }
        let candidate = directory.join(name);
        let Ok(metadata) = fs::metadata(&candidate) else {
            continue;
        };
        if metadata.is_file() && metadata.permissions().mode() & 0o111 != 0 {
            return Some(candidate);
        }
    }
    None
}

fn invoke(command: Command, seconds: u64) -> Result<Output> {
    process(command, None, Duration::from_secs(seconds))
        .context("Could not run a required host command")
}

fn run(command: Command, seconds: u64) -> Result<String> {
    let output = invoke(command, seconds)?;
    ensure!(output.success, "A required host command failed");
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

/// Run `df` against `path` or its closest existing ancestor and return the data
/// row. POSIX `-P` output keeps one filesystem per line, so the last row is the
/// filesystem that holds the path.
fn df_row(flags: &[&str], path: &Path) -> Result<String> {
    let target = closest_existing(path)?;
    let mut command = Command::new("df");
    command.args(flags).arg("--").arg(&target);
    let output = run(command, 15)?;
    output
        .lines()
        .last()
        .map(str::to_string)
        .ok_or_else(|| anyhow!("df produced no output"))
}

fn closest_existing(path: &Path) -> Result<PathBuf> {
    ensure!(path.is_absolute(), "Host path must be absolute");
    let mut candidate = Some(path);
    while let Some(current) = candidate {
        if current.exists() {
            return Ok(current.to_path_buf());
        }
        candidate = current.parent();
    }
    bail!("No existing ancestor for {}", path.display())
}

/// `df` reports sizes as bare 1024-blocks, so an integer column is enough.
fn parse_capacity(row: &str, index: usize) -> Result<u64> {
    let fields: Vec<&str> = row.split_whitespace().collect();
    fields
        .get(index)
        .and_then(|value| value.parse::<u64>().ok())
        .ok_or_else(|| anyhow!("Unexpected df output"))
}

/// `/proc/net/route` prints IPv4 values as little-endian hex words.
pub(super) fn parse_route_addr(value: &str) -> Option<Ipv4Addr> {
    let raw = u32::from_str_radix(value, 16).ok()?;
    Some(Ipv4Addr::from(raw.swap_bytes()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_managed_root_from_xdg() {
        let root = root_from(Some(PathBuf::from("/data/user")), None).unwrap();
        assert_eq!(root, PathBuf::from("/data/user/factorix"));
    }

    #[test]
    fn resolves_managed_root_from_home() {
        let root = root_from(None, Some(PathBuf::from("/home/operator"))).unwrap();
        assert_eq!(root, PathBuf::from("/home/operator/.local/share/factorix"));
    }

    #[test]
    fn rejects_relative_or_missing_bases() {
        assert!(root_from(Some(PathBuf::from("relative")), None).is_err());
        assert!(root_from(None, None).is_err());
        assert!(root_from(None, Some(PathBuf::from("relative"))).is_err());
    }

    #[test]
    fn parses_os_release_fields() {
        let release = parse_os_release(
            "NAME=\"Ubuntu\"\nID=ubuntu\nVERSION_ID=\"22.04\"\nPRETTY_NAME=\"Ubuntu 22.04.4 LTS\"\n",
        );
        assert_eq!(release.id, "ubuntu");
        assert_eq!(release.version_id, "22.04");
        assert_eq!(release.pretty_name, "Ubuntu 22.04.4 LTS");
    }

    #[test]
    fn parses_route_words() {
        assert_eq!(
            parse_route_addr("0100007F"),
            Some(Ipv4Addr::new(127, 0, 0, 1))
        );
        assert_eq!(
            parse_route_addr("0000A8C0"),
            Some(Ipv4Addr::new(192, 168, 0, 0))
        );
        assert_eq!(parse_route_addr("nonsense"), None);
    }

    #[test]
    fn parses_ip_addr_output() {
        let text = "2: eth0@if5    inet 10.20.30.40/24 brd 10.20.30.255 scope global eth0\n\
                    1: lo    inet 127.0.0.1/8 scope host lo\n";
        let found = parse_ip_addr(text);
        assert_eq!(found.len(), 2);
        assert_eq!(found[0].name, "eth0");
        assert_eq!(found[0].ipv4, Some(Ipv4Addr::new(10, 20, 30, 40)));
        assert_eq!(found[0].prefix, 24);
        assert_eq!(found[1].name, "lo");
    }

    #[test]
    fn secure_dir_is_idempotent_and_owner_only() {
        let base = std::env::temp_dir().join(format!("factorix-host-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let dir = base.join("managed");
        secure_dir(&dir).unwrap();
        assert!(dir.is_dir());
        assert_eq!(
            fs::metadata(&dir).unwrap().permissions().mode() & 0o777,
            0o700
        );
        secure_dir(&dir).unwrap();
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn secure_dir_refuses_symlinks() {
        let base =
            std::env::temp_dir().join(format!("factorix-host-symlink-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        std::os::unix::fs::symlink(&base, base.join("link")).unwrap();
        assert!(secure_dir(&base.join("link")).is_err());
        let _ = fs::remove_dir_all(&base);
    }
}
