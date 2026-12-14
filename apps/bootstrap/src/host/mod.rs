//! Host adapter for the FactoriX installer.
//!
//! Every platform fact the installer relies on comes from here: the managed
//! installation directory, the browser launcher, restricted directory
//! permissions and the read-only host facts used by preflight, port allocation
//! and network allocation. Implementations live in `linux.rs` and `windows.rs`
//! and expose the same contract:
//!
//! * `managed_root_path` / `managed_root` — the per-user managed directory
//!   (`$XDG_DATA_HOME/factorix` or `%LOCALAPPDATA%\FactoriX`). `managed_root`
//!   creates it restricted to the current user.
//! * `secure_dir` — create or tighten a managed directory (0700 on Linux,
//!   an explicit owner-only ACL on Windows).
//! * `open_browser` — launch the user's browser for a validated setup URL;
//!   a headless host returns an actionable error instead of pretending.
//! * `os_version`, `memory`, `disk_space`, `filesystem_type`, `inode_free`,
//!   `pending_reboot`, `tcp_listeners`, `reserved_port_ranges`, `routes`,
//!   `interfaces`, `firewall_state`, `find_executable` — read-only host facts.
//!
//! Nothing in this module creates Docker resources, writes installation state
//! or changes host configuration beyond the managed directory it owns. Facts
//! that cannot be measured without mutating the host are reported as errors or
//! as `None`, never as a fabricated success.

use anyhow::{anyhow, ensure, Result};
use std::net::{Ipv4Addr, Ipv6Addr};

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
pub use linux::{
    disk_space, filesystem_type, firewall_state, find_executable, inode_free, interfaces,
    managed_root, managed_root_path, memory, open_browser, os_version, pending_reboot,
    reserved_port_ranges, routes, secure_dir, tcp_listeners,
};

#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::{
    disk_space, filesystem_type, firewall_state, find_executable, inode_free, interfaces,
    managed_root, managed_root_path, memory, open_browser, os_version, pending_reboot,
    reserved_port_ranges, routes, secure_dir, tcp_listeners,
};

#[cfg(not(any(target_os = "linux", windows)))]
compile_error!("FactoriX host support is limited to Linux and Windows");

#[cfg(any(windows, test))]
pub(crate) fn parse_windows_whoami_sid(output: &str) -> Result<String> {
    let sid = output
        .lines()
        .find(|line| !line.trim().is_empty())
        .and_then(|line| line.rsplit_once(','))
        .map(|(_, sid)| sid.trim().trim_matches('"'))
        .filter(|sid| {
            sid.starts_with("S-1-")
                && sid.len() <= 128
                && sid.split('-').count() >= 4
                && sid.split('-').skip(1).all(|part| {
                    !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit())
                })
        })
        .ok_or_else(|| anyhow!("Could not determine the current Windows account SID"))?;
    Ok(sid.to_owned())
}

#[cfg(any(windows, test))]
pub(crate) fn windows_dir_acl_args(path: &std::path::Path, sid: &str) -> Vec<std::ffi::OsString> {
    vec![
        path.as_os_str().to_os_string(),
        "/inheritance:r".into(),
        "/grant:r".into(),
        format!("*{sid}:(OI)(CI)F").into(),
        "/Q".into(),
    ]
}

#[cfg(test)]
#[test]
fn parse_windows_whoami_sid_handles_workgroup_and_unicode_accounts() {
    for (account, sid) in [
        (r"pc-example\operator", "S-1-5-21-1-2-3-1002"),
        (r"AzureAD\Nguyễn Văn A", "S-1-12-1-123-456"),
    ] {
        let output = format!("\"{account}\",\"{sid}\"\r\n");
        assert_eq!(parse_windows_whoami_sid(&output).unwrap(), sid);
    }
    for bad in [r#""WORKGROUP\operator""#, r#""operator","S-1-5;calc""#, ""] {
        assert!(parse_windows_whoami_sid(bad).is_err());
    }
}

#[cfg(test)]
#[test]
fn windows_dir_acl_args_target_directory_only() {
    let path = std::path::Path::new(r"C:\Test Path");
    let expected = [r"C:\Test Path", "/inheritance:r", "/grant:r", "*S-1-5-21-1-2-3-1002:(OI)(CI)F", "/Q"]
        .map(std::ffi::OsString::from);
    assert_eq!(windows_dir_acl_args(path, "S-1-5-21-1-2-3-1002"), expected.to_vec());
}

/// Distribution information for the host the installer runs on.
#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct OsRelease {
    /// Stable identifier: `ubuntu`, `debian`, `rhel`, `windows`, ...
    pub id: String,
    /// Numeric version (`22.04`, `12`, `10.0.22631`).
    pub version_id: String,
    /// Human readable name shown to the operator.
    pub pretty_name: String,
    /// Architecture reported by the toolchain (`x86_64`).
    pub architecture: String,
}

/// Capacity of the filesystem that holds a given path.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct DiskSpace {
    pub total_bytes: u64,
    pub free_bytes: u64,
}

/// Host memory, in bytes. `swap_total_bytes` is `0` when the host has no swap.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct Memory {
    pub total_bytes: u64,
    pub available_bytes: u64,
    pub swap_total_bytes: u64,
}

/// One host interface address. `ipv4` is `None` when only the interface name is
/// known (for example when address enumeration is unavailable).
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Interface {
    pub name: String,
    pub ipv4: Option<Ipv4Addr>,
    pub prefix: u8,
}

/// Validate a URL that the installer is about to hand to a browser.
///
/// The setup wizard only ever opens `http`/`https` URLs for a loopback or LAN
/// host. Everything else is rejected before a process is spawned, so a request
/// payload can never smuggle extra arguments or a different scheme.
pub fn validate_url(url: &str) -> Result<()> {
    ensure!(
        !url.is_empty() && url.len() <= 2048,
        "Setup URL is empty or longer than 2048 characters"
    );
    ensure!(
        !url.chars().any(|c| c.is_control() || c.is_whitespace()),
        "Setup URL must not contain whitespace or control characters"
    );
    ensure!(
        !url.contains(['"', '\'', '`', '\\', '&', '|', ';', '<', '>', '^']),
        "Setup URL contains characters that are not allowed"
    );
    let (scheme, rest) = url
        .split_once("://")
        .ok_or_else(|| anyhow!("Setup URL must start with http:// or https://"))?;
    ensure!(
        matches!(scheme, "http" | "https"),
        "Only http:// and https:// URLs can be opened"
    );
    let authority = rest.split(['/', '?', '#']).next().unwrap_or_default();
    ensure!(!authority.is_empty(), "Setup URL has no host");
    ensure!(
        !authority.contains('@'),
        "Setup URL must not contain credentials"
    );
    let host = if let Some(tail) = authority.strip_prefix('[') {
        let (v6, after) = tail
            .split_once(']')
            .ok_or_else(|| anyhow!("Setup URL has an invalid IPv6 host"))?;
        match after.strip_prefix(':') {
            Some(port) => ensure!(
                port.parse::<u16>().map(|p| p > 0).unwrap_or(false),
                "Setup URL has an invalid port"
            ),
            None => ensure!(after.is_empty(), "Setup URL has trailing characters after its host"),
        }
        v6
    } else {
        let mut parts = authority.split(':');
        let host = parts.next().unwrap_or_default();
        if let Some(port) = parts.next() {
            ensure!(
                port.parse::<u16>().map(|p| p > 0).unwrap_or(false),
                "Setup URL has an invalid port"
            );
        }
        ensure!(parts.next().is_none(), "Setup URL has an invalid host");
        host
    };
    ensure!(
        valid_host(host),
        "Setup URL host is not a valid IP address or hostname"
    );
    Ok(())
}

fn valid_host(host: &str) -> bool {
    if host.parse::<Ipv4Addr>().is_ok() || host.parse::<Ipv6Addr>().is_ok() {
        return true;
    }
    if host.eq_ignore_ascii_case("localhost") {
        return true;
    }
    host.len() <= 253
        && host.split('.').all(|label| {
            let bytes = label.as_bytes();
            !bytes.is_empty()
                && bytes.len() <= 63
                && bytes[0].is_ascii_alphanumeric()
                && bytes[bytes.len() - 1].is_ascii_alphanumeric()
                && bytes
                    .iter()
                    .all(|b| b.is_ascii_alphanumeric() || *b == b'-')
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_setup_urls() {
        for url in [
            "http://127.0.0.1:8080/",
            "http://localhost:8080/setup",
            "https://192.168.10.20:8443/wizard?step=2",
            "http://[::1]:8080/",
            "http://factorix-demo.local:8080",
        ] {
            assert!(validate_url(url).is_ok(), "{url} should be accepted");
        }
    }

    #[test]
    fn rejects_dangerous_or_malformed_urls() {
        for url in [
            "",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://127.0.0.1:8080/ -a",
            "http://127.0.0.1:8080/&calc.exe",
            "http://user:secret@127.0.0.1:8080/",
            "http://127.0.0.1:0/",
            "http://127.0.0.1:99999/",
            "http://:8080/",
            "http://bad_host:8080/",
            "http://[::1:8080/",
        ] {
            assert!(validate_url(url).is_err(), "{url} should be rejected");
        }
    }

    #[test]
    fn rejects_host_without_scheme() {
        assert!(validate_url("127.0.0.1:8080").is_err());
    }
}
