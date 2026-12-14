//! Windows implementation of the host adapter.
//!
//! Windows has no `/proc`, so reads go through the built-in, read-only
//! management surfaces (`fsutil`, `netsh`, `reg`, `Get-CimInstance`,
//! `Get-NetRoute`, `Get-NetIPAddress`, `Get-NetTCPConnection`). Every call is
//! spawned directly with an argument vector — never through a shell string —
//! and is bounded by a timeout. Nothing here mutates the host except the
//! managed directory ACL that `secure_dir` applies on purpose.

use super::{DiskSpace, Interface, Memory, OsRelease};
use crate::docker::{process, Output};
use anyhow::{anyhow, bail, ensure, Context, Result};
use std::{
    collections::BTreeSet,
    fs,
    net::Ipv4Addr,
    os::windows::fs::MetadataExt,
    path::{Component, Path, PathBuf},
    process::Command,
    time::Duration,
};

const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

/// `%LOCALAPPDATA%\FactoriX`.
pub fn managed_root_path() -> Result<PathBuf> {
    root_from(std::env::var_os("LOCALAPPDATA").map(PathBuf::from))
}

/// Pure resolver so the layout can be tested without touching the real profile.
pub(super) fn root_from(local_app_data: Option<PathBuf>) -> Result<PathBuf> {
    let base = local_app_data
        .filter(|path| path.is_absolute())
        .ok_or_else(|| {
            anyhow!("%LOCALAPPDATA% is not set; cannot locate the FactoriX managed directory")
        })?;
    Ok(base.join("FactoriX"))
}

/// Resolve and create the managed directory, restricted to the current account.
pub fn managed_root() -> Result<PathBuf> {
    let root = managed_root_path()?;
    secure_dir(&root)?;
    Ok(root)
}

/// Create a managed directory whose ACL allows only the current account.
///
/// Inherited entries are removed (`/inheritance:r`) and the current account is
/// granted full control for this directory and its children (`(OI)(CI)F`).
/// The operation is idempotent; a junction or symbolic link is refused.
pub fn secure_dir(path: &Path) -> Result<()> {
    ensure!(
        path.is_absolute(),
        "Managed directory must be an absolute path"
    );
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            ensure!(
                meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT == 0,
                "Managed directory path is a reparse point"
            );
            ensure!(
                meta.is_dir(),
                "Managed path already exists and is not a directory"
            );
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            fs::create_dir_all(path)
                .with_context(|| format!("Could not create {}", path.display()))?;
        }
        Err(error) => {
            return Err(error).with_context(|| format!("Could not inspect {}", path.display()));
        }
    }
    let principal = current_principal()?;
    // Apply the inheritable grant only to the directory; recursive application
    // can strip inherited permissions from existing files.
    let mut command = Command::new("icacls");
    command.args(super::windows_dir_acl_args(path, &principal));
    let output = invoke(command, 120)?;
    ensure!(
        output.success,
        "Could not restrict permissions on the managed directory"
    );
    Ok(())
}

fn current_principal() -> Result<String> {
    let user = std::env::var("USERNAME").unwrap_or_default();
    ensure!(
        valid_account(&user),
        "The current Windows account name could not be determined"
    );
    let domain = std::env::var("USERDOMAIN").unwrap_or_default();
    Ok(if valid_account(&domain) {
        format!("{domain}\\{user}")
    } else {
        user
    })
}

fn valid_account(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 80
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.' | '$' | '\\'))
}

/// Open a validated setup URL with the registered protocol handler.
pub fn open_browser(url: &str) -> Result<()> {
    super::validate_url(url)?;
    let mut command = Command::new("rundll32.exe");
    command.arg("url.dll,FileProtocolHandler").arg(url);
    let output = invoke(command, 30)?;
    ensure!(
        output.success,
        "The browser launcher reported a failure; open {url} manually"
    );
    Ok(())
}

/// Windows version and build, from `Win32_OperatingSystem`.
pub fn os_version() -> Result<OsRelease> {
    let text = powershell(
        "$os=Get-CimInstance Win32_OperatingSystem; '{0}|{1}|{2}' -f $os.Caption,$os.Version,$os.BuildNumber",
    )?;
    let fields: Vec<&str> = text.split('|').map(str::trim).collect();
    ensure!(fields.len() == 3, "Windows did not report its version");
    Ok(OsRelease {
        id: "windows".to_string(),
        version_id: fields[1].to_string(),
        pretty_name: format!("{} (build {})", fields[0], fields[2]),
        architecture: std::env::consts::ARCH.to_string(),
    })
}

/// Physical and available memory, from `Win32_OperatingSystem` (reported in KB).
pub fn memory() -> Result<Memory> {
    let text = powershell(
        "$os=Get-CimInstance Win32_OperatingSystem; '{0}|{1}|{2}' -f $os.TotalVisibleMemorySize,$os.FreePhysicalMemory,$os.TotalVirtualMemorySize",
    )?;
    let fields: Vec<&str> = text.split('|').map(str::trim).collect();
    ensure!(fields.len() == 3, "Windows did not report its memory");
    let value = |index: usize| -> Result<u64> {
        fields
            .get(index)
            .and_then(|field| field.parse::<u64>().ok())
            .map(|kb| kb.saturating_mul(1024))
            .ok_or_else(|| anyhow!("Windows reported a malformed memory value"))
    };
    let total_bytes = value(0)?;
    let virtual_bytes = value(2)?;
    Ok(Memory {
        total_bytes,
        available_bytes: value(1)?,
        swap_total_bytes: virtual_bytes.saturating_sub(total_bytes),
    })
}

/// Capacity of the volume that holds `path`, from `fsutil volume diskfree`.
pub fn disk_space(path: &Path) -> Result<DiskSpace> {
    let volume = volume_of(path)?;
    let mut command = Command::new("fsutil");
    command.args(["volume", "diskfree"]).arg(&volume);
    let text = run(command, 20)?;
    let values = numbers(&text);
    ensure!(
        values.len() >= 2,
        "fsutil did not report the free space of {volume}"
    );
    Ok(DiskSpace {
        total_bytes: values[1],
        free_bytes: *values.get(2).unwrap_or(&values[0]),
    })
}

/// Filesystem name of the volume that holds `path`.
pub fn filesystem_type(path: &Path) -> Result<String> {
    let volume = volume_of(path)?;
    let mut command = Command::new("fsutil");
    command.args(["fsinfo", "volumeinfo"]).arg(&volume);
    let text = run(command, 20)?.to_ascii_uppercase();
    for known in ["REFS", "NTFS", "EXFAT", "FAT32", "FAT"] {
        if text.contains(known) {
            return Ok(known.to_ascii_lowercase());
        }
    }
    bail!("fsutil did not report the filesystem of {volume}")
}

/// NTFS has no fixed inode table, so free inodes are not a meaningful check.
pub fn inode_free(_path: &Path) -> Result<Option<u64>> {
    Ok(None)
}

/// Pending reboot markers left by Windows servicing operations.
pub fn pending_reboot() -> Result<Option<String>> {
    let keys = [
        r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
        r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
        r"HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\PendingFileRenameOperations",
    ];
    for key in keys {
        let mut command = Command::new("reg");
        command.args(["query", key]);
        let output = invoke(command, 20)?;
        if output.success {
            return Ok(Some(
                "Windows has a pending servicing or rename operation that needs a restart"
                    .to_string(),
            ));
        }
    }
    Ok(None)
}

/// Ports the host is currently listening on, from `Get-NetTCPConnection`.
pub fn tcp_listeners() -> Result<BTreeSet<u16>> {
    let text = powershell(
        "Get-NetTCPConnection -State Listen -ErrorAction Stop | ForEach-Object { $_.LocalPort }",
    )?;
    let mut ports = BTreeSet::new();
    for line in text.lines() {
        if let Ok(port) = line.trim().parse::<u16>() {
            ports.insert(port);
        }
    }
    ensure!(!ports.is_empty(), "Windows reported no TCP listeners");
    Ok(ports)
}

/// Ports Windows has reserved (Hyper-V/WinNAT excluded ranges).
pub fn reserved_port_ranges() -> Result<Vec<(u16, u16)>> {
    let mut command = Command::new("netsh");
    command.args([
        "int",
        "ipv4",
        "show",
        "excludedportrange",
        "protocol=tcp",
    ]);
    let text = run(command, 20)?;
    Ok(parse_excluded_ranges(&text))
}

pub(super) fn parse_excluded_ranges(text: &str) -> Vec<(u16, u16)> {
    let mut ranges = Vec::new();
    for line in text.lines() {
        let values = numbers(line);
        if values.len() != 2 {
            continue;
        }
        let (start, end) = (values[0], values[1]);
        if start == 0 || end < start || end > u16::MAX as u64 {
            continue;
        }
        ranges.push((start as u16, end as u16));
    }
    ranges
}

/// IPv4 routes on the host, from `Get-NetRoute`.
pub fn routes() -> Result<Vec<ipnet::Ipv4Net>> {
    let text = powershell(
        "Get-NetRoute -AddressFamily IPv4 -ErrorAction Stop | ForEach-Object { $_.DestinationPrefix }",
    )?;
    Ok(parse_routes(&text))
}

pub(super) fn parse_routes(text: &str) -> Vec<ipnet::Ipv4Net> {
    let mut routes = Vec::new();
    for line in text.lines() {
        let Ok(net) = line.trim().parse::<ipnet::Ipv4Net>() else {
            continue;
        };
        let net = net.trunc();
        if net.prefix_len() == 0 || routes.contains(&net) {
            continue;
        }
        routes.push(net);
    }
    routes
}

/// IPv4 interface addresses, from `Get-NetIPAddress`.
pub fn interfaces() -> Result<Vec<Interface>> {
    let text = powershell(
        "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | ForEach-Object { '{0}|{1}|{2}' -f $_.InterfaceAlias,$_.IPAddress,$_.PrefixLength }",
    )?;
    Ok(parse_interfaces(&text))
}

pub(super) fn parse_interfaces(text: &str) -> Vec<Interface> {
    let mut interfaces = Vec::new();
    for line in text.lines() {
        let fields: Vec<&str> = line.split('|').map(str::trim).collect();
        if fields.len() != 3 {
            continue;
        }
        let (Ok(ipv4), Ok(prefix)) = (fields[1].parse::<Ipv4Addr>(), fields[2].parse::<u8>()) else {
            continue;
        };
        interfaces.push(Interface {
            name: fields[0].to_string(),
            ipv4: Some(ipv4),
            prefix,
        });
    }
    interfaces
}

/// Enabled state of the Windows Firewall profiles.
pub fn firewall_state() -> Result<Option<String>> {
    let text = powershell(
        "Get-NetFirewallProfile -ErrorAction Stop | ForEach-Object { '{0}:{1}' -f $_.Name,$_.Enabled }",
    )?;
    let state = text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>()
        .join(", ");
    Ok(if state.is_empty() { None } else { Some(state) })
}

/// Locate an executable on `PATH`, honouring `PATHEXT`.
pub fn find_executable(name: &str) -> Option<PathBuf> {
    if name.is_empty() || name.contains(['\\', '/', ':']) {
        return None;
    }
    let path = std::env::var_os("PATH")?;
    let extensions: Vec<String> = std::env::var("PATHEXT")
        .unwrap_or_else(|_| ".EXE;.CMD;.BAT".to_string())
        .split(';')
        .map(|extension| extension.trim().to_ascii_lowercase())
        .filter(|extension| !extension.is_empty())
        .collect();
    for directory in std::env::split_paths(&path) {
        if !directory.is_absolute() {
            continue;
        }
        for extension in std::iter::once(String::new()).chain(extensions.iter().cloned()) {
            let candidate = directory.join(format!("{name}{extension}"));
            if fs::metadata(&candidate)
                .map(|meta| meta.is_file())
                .unwrap_or(false)
            {
                return Some(candidate);
            }
        }
    }
    None
}

fn volume_of(path: &Path) -> Result<String> {
    match path.components().next() {
        Some(Component::Prefix(prefix)) => {
            let text = prefix.as_os_str().to_string_lossy().to_string();
            ensure!(
                text.len() == 2 && text.ends_with(':') && path.is_absolute(),
                "Path is not on a local drive"
            );
            Ok(text)
        }
        _ => bail!("Path is not on a local drive"),
    }
}

fn numbers(text: &str) -> Vec<u64> {
    text.split(|c: char| !c.is_ascii_digit())
        .filter(|token| !token.is_empty())
        .filter_map(|token| token.parse::<u64>().ok())
        .collect()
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

fn powershell(script: &str) -> Result<String> {
    let mut command = Command::new("powershell.exe");
    command.args(["-NoProfile", "-NonInteractive", "-Command", script]);
    let output = invoke(command, 60)?;
    ensure!(output.success, "A Windows management query failed");
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_managed_root_from_local_app_data() {
        let root = root_from(Some(PathBuf::from(r"C:\Users\operator\AppData\Local"))).unwrap();
        assert_eq!(
            root,
            PathBuf::from(r"C:\Users\operator\AppData\Local\FactoriX")
        );
    }

    #[test]
    fn rejects_missing_or_relative_local_app_data() {
        assert!(root_from(None).is_err());
        assert!(root_from(Some(PathBuf::from("relative"))).is_err());
    }

    #[test]
    fn parses_fsutil_diskfree() {
        let text = "Total free bytes        : 1073741824\nTotal bytes             : 26843545600\nTotal available free bytes : 3221225472\n";
        let values = numbers(text);
        assert_eq!(values, vec![1073741824, 26843545600, 3221225472]);
    }

    #[test]
    fn parses_excluded_port_ranges() {
        let text = "Protocol tcp Port Exclusion Ranges\n\nStart Port    End Port\n----------    --------\n     50000       50059     *\n";
        assert_eq!(parse_excluded_ranges(text), vec![(50000, 50059)]);
    }

    #[test]
    fn parses_route_prefixes() {
        let routes = parse_routes("0.0.0.0/0\n127.0.0.0/8\n192.168.10.0/24\n192.168.10.0/24\n");
        assert_eq!(
            routes,
            vec![
                "127.0.0.0/8".parse::<ipnet::Ipv4Net>().unwrap(),
                "192.168.10.0/24".parse::<ipnet::Ipv4Net>().unwrap()
            ]
        );
    }

    #[test]
    fn parses_interface_addresses() {
        let found = parse_interfaces("Ethernet|192.168.10.20|24\nLoopback Pseudo-Interface 1|127.0.0.1|8\n");
        assert_eq!(found.len(), 2);
        assert_eq!(found[0].name, "Ethernet");
        assert_eq!(found[0].ipv4, Some(Ipv4Addr::new(192, 168, 10, 20)));
        assert_eq!(found[0].prefix, 24);
    }

    #[test]
    fn rejects_accounts_with_injection_characters() {
        assert!(valid_account("operator"));
        assert!(valid_account("FACTORY\\operator"));
        assert!(!valid_account("operator /grant:r everyone:F"));
        assert!(!valid_account(""));
    }
}
