//! Static, read-only preflight report.
//!
//! Every check in this module either measures something for real or reports
//! `NOT_VERIFIED` / `SKIPPED` with the module that owns the evidence. Nothing
//! here creates Docker resources, writes installation state or opens an HTTP
//! request; the active owned probe and package verification are separate,
//! consented steps that hand their own [`CheckResult`]s to [`blocked`] together
//! with this report.
//!
//! The result contract mirrors the setup plan: `check_id`, `status`,
//! `observed`, `expected`, `message`, `remediation`, `required`, `source`,
//! `measured_at`, `redacted_details`.

use crate::{docker::Docker, host, network};
use anyhow::{ensure, Context, Result};
use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    fmt, fs,
    io::Read,
    net::{Ipv4Addr, TcpListener},
    path::Path,
};

/// Version of the thresholds below. They come from the setup plan and are not
/// yet benchmarked, so every threshold result says so.
pub const POLICY_VERSION: &str = "preflight-policy-1";

const GIB: u64 = 1024 * 1024 * 1024;
const MIN_CORES: u64 = 4;
const RECOMMENDED_CORES: u64 = 8;
const MIN_MEMORY: u64 = 8 * GIB;
const RECOMMENDED_MEMORY: u64 = 16 * GIB;
const MIN_FREE_DISK: u64 = 30 * GIB;
const RECOMMENDED_FREE_DISK: u64 = 100 * GIB;
const MIN_COMPOSE: (u64, u64) = (2, 20);
const MIN_ENGINE: (u64, u64) = (20, 10);
const MIN_WINDOWS_BUILD: u64 = 19041;
const MIN_FREE_INODES: u64 = 10_000;

/// Owner of a check this report deliberately does not evaluate.
const STATIC: &str = "preflight-static";
const PROBE: &str = "active-probe";
const PACKAGE: &str = "package-verification";
const INSTALL: &str = "installation";
const VERIFICATION: &str = "verification";

/// Outcome of one preflight check.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum Status {
    /// Requirement met with measured evidence.
    Pass,
    /// Installable, but the operator must understand the risk.
    Warning,
    /// A safe, bounded remedy exists; re-check after applying it.
    FixAvailable,
    /// Installation must not continue.
    Blocked,
    /// Required evidence could not be collected without mutating the host.
    NotVerified,
    /// Deliberately not run here; another step owns the evidence.
    Skipped,
}

impl Status {
    /// Stable wire name for JSON, CLI and the wizard.
    pub fn as_str(self) -> &'static str {
        match self {
            Status::Pass => "PASS",
            Status::Warning => "WARNING",
            Status::FixAvailable => "FIX_AVAILABLE",
            Status::Blocked => "BLOCKED",
            Status::NotVerified => "NOT_VERIFIED",
            Status::Skipped => "SKIPPED",
        }
    }

    /// Human label; the plan spells `FIX_AVAILABLE` as "FIX AVAILABLE".
    #[cfg(test)]
    pub fn label(self) -> &'static str {
        match self {
            Status::FixAvailable => "FIX AVAILABLE",
            Status::NotVerified => "NOT VERIFIED",
            other => other.as_str(),
        }
    }
}

impl fmt::Display for Status {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

/// One preflight observation.
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct CheckResult {
    pub check_id: String,
    pub status: Status,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub observed: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub expected: Option<String>,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remediation: Option<String>,
    pub required: bool,
    pub source: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub measured_at: Option<Timestamp>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub redacted_details: Option<String>,
}

impl CheckResult {
    fn new(
        check_id: &str,
        status: Status,
        required: bool,
        source: &str,
        message: impl Into<String>,
    ) -> Self {
        Self {
            check_id: check_id.to_string(),
            status,
            observed: None,
            expected: None,
            message: message.into(),
            remediation: None,
            required,
            source: source.to_string(),
            measured_at: Some(Timestamp::now()),
            redacted_details: None,
        }
    }

    fn observed(mut self, value: impl Into<String>) -> Self {
        self.observed = Some(value.into());
        self
    }

    fn expected(mut self, value: impl Into<String>) -> Self {
        self.expected = Some(value.into());
        self
    }

    fn remediation(mut self, value: impl Into<String>) -> Self {
        self.remediation = Some(value.into());
        self
    }

    fn details(mut self, value: impl Into<String>) -> Self {
        self.redacted_details = Some(value.into());
        self
    }

    fn unmeasured(mut self) -> Self {
        self.measured_at = None;
        self
    }
}

/// True when the collected results forbid installation.
///
/// `BLOCKED` always stops. A required check that is `FIX_AVAILABLE`,
/// `NOT_VERIFIED` or `SKIPPED` also stops, because "not measured" is never a
/// pass. `WARNING` never stops: the plan uses it for risks the operator
/// accepts, including the not-yet-benchmarked resource thresholds.
pub fn blocked(checks: &[CheckResult]) -> bool {
    checks.iter().any(|check| {
        check.status == Status::Blocked
            || (check.required
                && matches!(
                    check.status,
                    Status::FixAvailable | Status::NotVerified | Status::Skipped
                ))
    })
}

/// Run every static preflight group. Read-only: Docker is only queried, the
/// package is only opened for reading, and no host file is created.
pub fn report(docker: &Docker, package: &Path) -> Result<Vec<CheckResult>> {
    ensure!(
        !package.as_os_str().is_empty(),
        "A package path is required to run preflight"
    );
    let info = docker
        .json(&["info", "--format", "{{json .}}"])
        .ok();
    let info = info.as_ref();
    let mut checks = Vec::new();
    checks.extend(os_checks(docker, package));
    checks.extend(docker_checks(docker, info));
    checks.extend(hardware_checks(info));
    checks.extend(network_checks(docker));
    checks.extend(package_checks(package));
    Ok(checks)
}

fn pass(check_id: &str, message: impl Into<String>) -> CheckResult {
    CheckResult::new(check_id, Status::Pass, true, STATIC, message)
}

fn warn(check_id: &str, message: impl Into<String>) -> CheckResult {
    CheckResult::new(check_id, Status::Warning, true, STATIC, message)
}

fn stop(check_id: &str, message: impl Into<String>) -> CheckResult {
    CheckResult::new(check_id, Status::Blocked, true, STATIC, message)
}

fn unverified(check_id: &str, required: bool, message: impl Into<String>) -> CheckResult {
    CheckResult::new(check_id, Status::NotVerified, required, STATIC, message)
}

/// A check owned by another step: reported so the operator sees the whole
/// matrix, but never counted as this report's evidence.
fn owned(check_id: &str, owner: &str, message: impl Into<String>) -> CheckResult {
    CheckResult::new(check_id, Status::NotVerified, false, owner, message).unmeasured()
}

fn deferred(check_id: &str, owner: &str, message: impl Into<String>) -> CheckResult {
    CheckResult::new(check_id, Status::Skipped, false, owner, message).unmeasured()
}

// ---------------------------------------------------------------- OS group --

fn os_checks(docker: &Docker, package: &Path) -> Vec<CheckResult> {
    let family = std::env::consts::OS;
    let mut checks = vec![match family {
        "linux" | "windows" => pass("OS-01", format!("Host operating system is {family}"))
            .observed(family)
            .expected("Windows 10/11 x64 or Linux x86-64 with a local Docker Engine"),
        other => stop("OS-01", format!("Host operating system {other} is not supported"))
            .observed(other)
            .expected("Windows 10/11 x64 or Linux x86-64"),
    }];

    checks.push(match host::os_version() {
        Ok(release) => classify_os_release(&release),
        Err(_) => unverified(
            "OS-02",
            true,
            "The host release could not be read, so the supported-platform check was not measured",
        )
        .remediation("Run setup as the interactive user and confirm the operating system version"),
    });

    let arch = std::env::consts::ARCH;
    checks.push(if arch == "x86_64" {
        pass("OS-03", "Host CPU architecture is x86-64").observed(arch)
    } else {
        stop("OS-03", format!("Host CPU architecture {arch} is not supported")).observed(arch)
    });

    checks.push(if usize::BITS == 64 && arch == "x86_64" {
        pass("OS-04", "64-bit executables and linux/amd64 images are supported").observed("64-bit x86-64")
    } else {
        stop("OS-04", "Host cannot run 64-bit linux/amd64 images").observed(format!("{}-bit {arch}", usize::BITS))
    });

    checks.push(
        match docker.text(&["version", "--format", "{{.Server.Version}}"]) {
            Ok(version) if !version.is_empty() => pass(
                "OS-05",
                "The current user can reach the Docker daemon",
            )
            .observed(format!("Docker server {version}")),
            _ => unverified(
                "OS-05",
                false,
                "Docker daemon reachability is reported under DK-02; host privileges were not measured here",
            ),
        },
    );

    checks.push(
        match std::env::current_exe() {
            Ok(path) => pass("OS-06", "The setup process is executing").observed(format!(
                "pid {} ({})",
                std::process::id(),
                path.file_name()
                    .map(|name| name.to_string_lossy().to_string())
                    .unwrap_or_else(|| "factorixctl".to_string())
            )),
            Err(_) => unverified("OS-06", true, "The running setup executable could not be identified"),
        },
    );

    checks.push(clock_check());
    checks.push(filesystem_access_check(package));

    checks.push(match host::find_executable("docker") {
        Some(path) => unverified(
            "OS-09",
            false,
            "Host security policy cannot be inspected without elevation; an executable policy would surface as a Docker failure",
        )
        .observed(format!("Docker CLI resolved at {}", path.display())),
        None => unverified(
            "OS-09",
            false,
            "The Docker CLI was not found on PATH, so executable policy was not evaluated",
        ),
    });

    checks.push(match host::pending_reboot() {
        Ok(Some(reason)) => warn("OS-10", reason),
        Ok(None) => pass("OS-10", "No pending reboot marker was found"),
        Err(_) => unverified("OS-10", false, "Pending reboot state could not be read"),
    });

    checks
}

fn classify_os_release(release: &host::OsRelease) -> CheckResult {
    let observed = format!(
        "{} {} ({})",
        release.pretty_name.trim(),
        release.version_id.trim(),
        release.architecture
    );
    if release.id == "windows" {
        let build = release
            .version_id
            .split('.')
            .nth(2)
            .and_then(|build| build.parse::<u64>().ok());
        return match build {
            Some(build) if build >= MIN_WINDOWS_BUILD => pass(
                "OS-02",
                format!("Windows build {build} meets the Docker Desktop requirement"),
            )
            .observed(observed)
            .expected("Windows 10 build 19041 or later, or Windows 11"),
            Some(build) => warn(
                "OS-02",
                format!("Windows build {build} predates the Docker Desktop requirement of {MIN_WINDOWS_BUILD}"),
            )
            .observed(observed),
            None => unverified(
                "OS-02",
                true,
                "The Windows build number could not be parsed, so support is not verified",
            )
            .observed(observed),
        };
    }
    let minimum = match release.id.as_str() {
        "ubuntu" => Some("20.04"),
        "debian" => Some("11"),
        "rhel" | "rocky" | "almalinux" => Some("9"),
        "centos" => Some("9"),
        "fedora" => Some("39"),
        _ => None,
    };
    match minimum {
        Some(minimum) if version_at_least(&release.version_id, minimum) => pass(
            "OS-02",
            format!("{} is at or above the tested minimum {minimum}", release.pretty_name),
        )
        .observed(observed)
        .expected("Any Docker-compatible Linux x86-64; Ubuntu 20.04+, Debian 11+, RHEL 9+ are the tested list"),
        Some(minimum) => warn(
            "OS-02",
            format!("{} is older than the tested minimum {minimum}", release.version_id),
        )
        .observed(observed),
        None => warn(
            "OS-02",
            format!("{} is not on the tested Linux list", release.pretty_name),
        )
        .observed(observed)
        .expected("Any Docker-compatible Linux x86-64; only that combination is committed for Task 1"),
    }
}

fn clock_check() -> CheckResult {
    let now = Timestamp::now();
    let observed = now.to_string();
    if now.to_zoned(jiff::tz::TimeZone::UTC).year() < 2024 {
        warn(
            "OS-07",
            "The system clock is set before 2024; TLS validity and timestamps would be wrong",
        )
        .observed(observed)
        .remediation("Set the host clock before installing; Setup does not require internet time sync")
    } else {
        pass("OS-07", "System clock is plausible for local TLS and timestamps").observed(observed)
    }
}

/// What the `package` argument points at: a distribution archive or an
/// already extracted package directory. Both are valid inputs for Setup.
enum PackageKind {
    Archive(u64),
    Directory,
}

fn package_kind(package: &Path) -> std::result::Result<PackageKind, String> {
    let meta = fs::symlink_metadata(package)
        .map_err(|_| format!("The package {} does not exist", package.display()))?;
    if meta.file_type().is_symlink() {
        return Err(
            "The package path is a symbolic link; Setup only reads a real archive or directory"
                .to_string(),
        );
    }
    if meta.is_file() {
        if meta.len() == 0 {
            return Err("The distribution archive is empty".to_string());
        }
        Ok(PackageKind::Archive(meta.len()))
    } else if meta.is_dir() {
        Ok(PackageKind::Directory)
    } else {
        Err("The package path is neither a regular archive nor a directory".to_string())
    }
}

fn filesystem_access_check(package: &Path) -> CheckResult {
    let kind = match package_kind(package) {
        Ok(kind) => kind,
        Err(reason) => {
            return stop("OS-08", reason)
                .observed(format!("unreadable: {}", package.display()));
        }
    };
    let readable = match kind {
        PackageKind::Archive(_) => {
            let mut probe = [0u8; 4];
            fs::File::open(package)
                .and_then(|mut file| file.read(&mut probe))
                .is_ok()
        }
        PackageKind::Directory => fs::read_dir(package).is_ok(),
    };
    if !readable {
        return stop(
            "OS-08",
            format!("The package {} cannot be read", package.display()),
        )
        .observed(format!("unreadable: {}", package.display()))
        .remediation("Move the distribution package to a directory the current user can read");
    }
    match managed_write_evidence() {
        Ok(Some(evidence)) => pass(
            "OS-08",
            "The package is readable and managed installation state is writable",
        )
        .observed(evidence),
        Ok(None) => unverified(
            "OS-08",
            false,
            "The package is readable; managed-directory write access is proven by the first installation write, which this read-only report does not perform",
        )
        .observed(format!("readable: {}", package.display()))
        .remediation("Installation re-checks writability before it writes any state"),
        Err(_) => stop(
            "OS-08",
            "Existing managed installation state cannot be written by the current user",
        )
        .observed(host::managed_root_path().map(|root| root.display().to_string()).unwrap_or_default())
        .remediation("Fix ownership of the managed directory or run setup as the account that owns it"),
    }
}

/// Writability evidence that requires no mutation: opening an existing managed
/// file for writing proves the permission without changing its contents.
fn managed_write_evidence() -> Result<Option<String>> {
    let root = host::managed_root_path()?;
    for name in ["registry.json", "journal.json"] {
        let path = root.join(name);
        if !path.exists() {
            continue;
        }
        fs::OpenOptions::new()
            .write(true)
            .open(&path)
            .with_context(|| format!("Existing managed state {name} is not writable"))?;
        return Ok(Some(format!("{name} is writable")));
    }
    Ok(None)
}
// ------------------------------------------------------------ Docker group --

fn field<'a>(info: Option<&'a Value>, key: &str) -> Option<&'a str> {
    info?.get(key)?.as_str()
}

fn number(info: Option<&Value>, key: &str) -> Option<u64> {
    info?.get(key)?.as_u64()
}

fn docker_checks(docker: &Docker, info: Option<&Value>) -> Vec<CheckResult> {
    let mut checks = Vec::new();

    checks.push(match host::find_executable("docker") {
        Some(path) => pass("DK-01", "Docker CLI executable was found").observed(path.display().to_string()),
        None => stop("DK-01", "The Docker CLI executable is not on PATH"),
    });

    checks.push(match field(info, "ServerVersion") {
        Some(version) => pass("DK-02", "The Docker daemon is running").observed(format!("server {version}")),
        None => stop("DK-02", "The Docker daemon did not answer through the selected context"),
    });

    checks.push(match docker.text(&["version", "--format", "{{.Server.APIVersion}}"]) {
        Ok(api) if !api.is_empty() => pass("DK-03", "The CLI can talk to the engine API").observed(format!("API {api}")),
        _ => stop("DK-03", "The Docker CLI could not reach the engine API"),
    });

    let compose = docker.text(&["compose", "version", "--short"]).ok();
    checks.push(match compose.as_deref() {
        Some(version) if !version.trim().is_empty() => {
            pass("DK-04", "The Docker Compose V2 plugin is available").observed(version.trim())
        }
        _ => stop("DK-04", "The Docker Compose V2 plugin is required but not available")
            .remediation("Install the Docker Compose plugin for the current Docker Engine"),
    });

    checks.push(match compose.as_deref().and_then(parse_version) {
        Some(version) if version >= MIN_COMPOSE => pass(
            "DK-05",
            "Compose supports every feature the distribution package uses",
        )
        .observed(format!("compose {}.{}", version.0, version.1)),
        Some(version) => stop(
            "DK-05",
            format!("Compose {}.{} is older than the required {}.{}", version.0, version.1, MIN_COMPOSE.0, MIN_COMPOSE.1),
        ),
        None => unverified(
            "DK-05",
            false,
            "The Compose version could not be measured, so feature compatibility is not verified",
        ),
    });

    checks.push(match docker.text(&["context", "show"]) {
        Ok(context) if context == docker.context => pass(
            "DK-06",
            "The CLI uses the same local Docker context the installer verified",
        )
        .observed(context),
        Ok(context) => stop(
            "DK-06",
            "The Docker context changed after the daemon was identified",
        )
        .observed(format!("expected {}, found {context}", docker.context)),
        Err(_) => stop("DK-06", "The active Docker context could not be confirmed"),
    });

    checks.push(match docker.text(&["ps", "--format", "{{.ID}}"]) {
        Ok(_) => unverified(
            "DK-07",
            false,
            "Read access to the daemon is confirmed; write permissions are proven when the installation creates its first owned resource",
        ),
        Err(_) => stop("DK-07", "The current user cannot query the Docker daemon"),
    });

    checks.push(match field(info, "OSType") {
        Some("linux") => pass("DK-08", "Docker runs Linux containers").observed("linux"),
        Some(other) => stop(
            "DK-08",
            "Docker is configured for a container OS this package cannot run",
        )
        .observed(other),
        None => unverified("DK-08", false, "Docker did not report its container OS"),
    });

    checks.push(match field(info, "Architecture") {
        Some(arch) if matches!(arch, "x86_64" | "amd64") => {
            pass("DK-09", "Docker architecture matches the image archive").observed(arch)
        }
        Some(arch) => stop("DK-09", "Docker architecture does not match the image archive").observed(arch),
        None => unverified("DK-09", false, "Docker did not report its architecture"),
    });

    checks.push(match field(info, "Driver") {
        Some("overlay2") => pass("DK-10", "Storage driver is overlay2").observed("overlay2"),
        Some(driver) => warn("DK-10", "Storage driver is supported but not the tested default")
            .observed(driver),
        None => unverified("DK-10", false, "Docker did not report its storage driver"),
    });

    checks.push(match (number(info, "NCPU"), number(info, "MemTotal")) {
        (Some(cores), Some(memory)) if cores > 0 && memory > 0 => pass(
            "DK-11",
            "Docker reports usable CPU and memory limits",
        )
        .observed(format!("{cores} cores, {} RAM", gib(memory))),
        _ => unverified("DK-11", false, "Docker did not report its resource limits"),
    });

    checks.push(match field(info, "DockerRootDir") {
        Some(root) if cfg!(windows) => warn(
            "DK-12",
            "Docker Desktop stores images and volumes inside its Linux VM, so this path is not the physical disk",
        )
        .observed(root),
        Some(root) => pass("DK-12", "Docker data root was identified").observed(root),
        None => unverified("DK-12", false, "Docker did not report its data root"),
    });

    checks.push(match docker.text(&["ps", "-a", "--format", "{{.ID}}"]) {
        Ok(listing) => {
            let count = listing.lines().filter(|line| !line.trim().is_empty()).count();
            if count == 0 {
                pass("DK-13", "No containers exist on this daemon").observed("0 containers")
            } else {
                warn(
                    "DK-13",
                    "Existing containers share this daemon; they are never adopted by name",
                )
                .observed(format!("{count} containers"))
                .remediation("FactoriX only manages resources carrying its own ownership labels")
            }
        }
        Err(_) => unverified("DK-13", false, "Existing containers could not be listed"),
    });

    checks.push(match docker.text(&["image", "ls", "--format", "{{.ID}}"]) {
        Ok(listing) => {
            let count = listing.lines().filter(|line| !line.trim().is_empty()).count();
            pass("DK-14", "Image cache was inspected").observed(format!("{count} cached images"))
        }
        Err(_) => unverified("DK-14", false, "The image cache could not be listed"),
    });

    checks.push(deferred(
        "DK-15",
        PROBE,
        "Container create/run/remove is verified by the consented active probe, which is not part of this read-only report",
    ));
    checks.push(deferred(
        "DK-16",
        INSTALL,
        "compose config validation runs against the generated compose.yaml after the plan is confirmed",
    ));

    checks.push(match field(info, "ServerVersion").and_then(parse_version) {
        Some(version) if version >= MIN_ENGINE => pass(
            "DK-17",
            "The engine supports the restart policies the package uses",
        )
        .observed(format!("engine {}.{}", version.0, version.1)),
        Some(version) => warn(
            "DK-17",
            format!("Engine {}.{} is older than {}.{}", version.0, version.1, MIN_ENGINE.0, MIN_ENGINE.1),
        ),
        None => unverified("DK-17", false, "The engine version could not be parsed"),
    });

    checks
}

// ---------------------------------------------------------- Hardware group --

fn hardware_checks(info: Option<&Value>) -> Vec<CheckResult> {
    let mut checks = Vec::new();
    let policy = format!("policy {POLICY_VERSION}: thresholds are not benchmarked yet");

    checks.push(match number(info, "NCPU") {
        Some(cores) if cores >= RECOMMENDED_CORES => pass(
            "HW-01",
            "Logical CPU count meets the recommended demo level",
        )
        .observed(format!("{cores} cores"))
        .details(policy.as_str()),
        Some(cores) if cores >= MIN_CORES => warn(
            "HW-01",
            "Logical CPU count is above the experimental minimum but below the recommended demo level",
        )
        .observed(format!("{cores} cores"))
        .expected(format!("{MIN_CORES} minimum, {RECOMMENDED_CORES} recommended"))
        .details(policy.as_str()),
        Some(cores) => warn(
            "HW-01",
            "Logical CPU count is below the experimental minimum; startup may be slow",
        )
        .observed(format!("{cores} cores"))
        .details(policy.as_str()),
        None => unverified("HW-01", false, "Docker did not report the usable CPU count"),
    });

    checks.push(owned(
        "HW-02",
        PROBE,
        "CPU instruction support is proven by running the real startup workload, not by the architecture string",
    ));

    checks.push(match host::memory() {
        Ok(memory) => {
            let observed = format!(
                "{} total, {} available, {} swap",
                gib(memory.total_bytes),
                gib(memory.available_bytes),
                gib(memory.swap_total_bytes)
            );
            let check = if memory.total_bytes >= RECOMMENDED_MEMORY {
                pass("HW-03", "Physical memory meets the recommended demo level")
            } else if memory.total_bytes >= MIN_MEMORY {
                warn("HW-03", "Physical memory is above the minimum but below the recommended demo level")
            } else {
                warn("HW-03", "Physical memory is below the experimental minimum")
            };
            check
                .observed(observed)
                .expected(format!("{} minimum, {} recommended", gib(MIN_MEMORY), gib(RECOMMENDED_MEMORY)))
                .details(policy.as_str())
        }
        Err(_) => unverified("HW-03", false, "Physical memory could not be read"),
    });

    checks.push(match host::memory() {
        Ok(memory) if memory.available_bytes > 0 && memory.available_bytes < 4 * GIB => warn(
            "HW-04",
            "Available memory is low right now; close other workloads before installing",
        )
        .observed(gib(memory.available_bytes)),
        Ok(memory) => pass("HW-04", "Available memory was measured").observed(gib(memory.available_bytes)),
        Err(_) => unverified("HW-04", false, "Available memory could not be read"),
    });

    checks.push(match number(info, "MemTotal") {
        Some(memory) if memory >= RECOMMENDED_MEMORY => pass(
            "HW-05",
            "Memory available to the Docker runtime meets the recommended level",
        )
        .observed(gib(memory))
        .details(policy.as_str()),
        Some(memory) if memory >= MIN_MEMORY => warn(
            "HW-05",
            "Memory available to the Docker runtime is above the minimum but below the recommendation",
        )
        .observed(gib(memory))
        .details(policy.as_str()),
        Some(memory) => warn(
            "HW-05",
            "Memory available to the Docker runtime is below the experimental minimum",
        )
        .observed(gib(memory))
        .details(policy.as_str()),
        None => unverified("HW-05", false, "Docker did not report its memory limit"),
    });

    checks.push(match host::memory() {
        Ok(memory) if memory.swap_total_bytes == 0 && cfg!(target_os = "linux") => warn(
            "HW-06",
            "The host has no swap; database initialization raises the risk of an out-of-memory stop",
        )
        .observed("swap 0 B"),
        Ok(memory) => pass("HW-06", "Swap or page file was measured").observed(gib(memory.swap_total_bytes)),
        Err(_) => unverified("HW-06", false, "Swap state could not be read"),
    });

    let managed_root = host::managed_root_path().ok();
    let managed_disk = managed_root.as_deref().and_then(|path| host::disk_space(path).ok());
    let docker_root = field(info, "DockerRootDir")
        .filter(|_| !cfg!(windows))
        .and_then(|root| host::disk_space(Path::new(root)).ok());

    let mut observed = Vec::new();
    if let Some(disk) = managed_disk {
        observed.push(format!("managed filesystem {} total", gib(disk.total_bytes)));
    }
    if let Some(disk) = docker_root {
        observed.push(format!("Docker data filesystem {} total", gib(disk.total_bytes)));
    }
    checks.push(if observed.is_empty() {
        unverified("HW-07", false, "Neither the managed directory nor the Docker data root could be measured")
    } else {
        pass("HW-07", "Disk capacity was measured").observed(observed.join(", "))
    });

    let free = [managed_disk.map(|disk| disk.free_bytes), docker_root.map(|disk| disk.free_bytes)]
        .into_iter()
        .flatten()
        .min();
    checks.push(match free {
        Some(free) if free >= RECOMMENDED_FREE_DISK => pass(
            "HW-08",
            "Free disk space meets the recommended demo level",
        )
        .observed(gib(free))
        .details(policy.as_str()),
        Some(free) if free >= MIN_FREE_DISK => warn(
            "HW-08",
            "Free disk space is above the experimental minimum but below the demo recommendation",
        )
        .observed(gib(free))
        .expected(format!("{} minimum, {} recommended", gib(MIN_FREE_DISK), gib(RECOMMENDED_FREE_DISK)))
        .details(policy.as_str()),
        Some(free) => warn(
            "HW-08",
            "Free disk space is below the experimental minimum; image import and database initialization may fail",
        )
        .observed(gib(free))
        .details(policy.as_str()),
        None => unverified("HW-08", false, "Free disk space could not be measured"),
    });

    checks.push(match managed_root.as_deref().map(host::filesystem_type) {
        Some(Ok(kind)) if matches!(kind.as_str(), "ext4" | "xfs" | "btrfs" | "ntfs") => {
            pass("HW-09", "Filesystem type is supported for database workloads").observed(kind)
        }
        Some(Ok(kind)) => warn(
            "HW-09",
            "Filesystem type is not one of the tested database filesystems",
        )
        .observed(kind),
        Some(Err(_)) => unverified("HW-09", false, "The managed filesystem type could not be read"),
        None => unverified("HW-09", false, "The managed directory could not be resolved"),
    });

    checks.push(match managed_root.as_deref().map(host::inode_free) {
        Some(Ok(Some(free))) if free >= MIN_FREE_INODES => {
            pass("HW-10", "The filesystem has enough free inodes").observed(free.to_string())
        }
        Some(Ok(Some(free))) => warn(
            "HW-10",
            "The filesystem is low on inodes; container layer creation may fail",
        )
        .observed(free.to_string()),
        Some(Ok(None)) => pass(
            "HW-10",
            "This filesystem has no inode table (NTFS), so free inodes do not apply",
        ),
        _ => unverified("HW-10", false, "Free inodes could not be read"),
    });

    checks.push(match managed_write_evidence() {
        Ok(Some(evidence)) => pass("HW-11", "Container data can be written to the managed filesystem")
            .observed(evidence),
        Ok(None) => unverified(
            "HW-11",
            false,
            "Write permission is proven by the installation's first owned write, which this read-only report does not perform",
        ),
        Err(_) => warn(
            "HW-11",
            "Existing managed state cannot be written by the current user",
        ),
    });

    checks.push(owned(
        "HW-12",
        PROBE,
        "Create/write/read/delete is verified by the consented active probe in a temporary volume",
    ));
    checks.push(owned(
        "HW-13",
        INSTALL,
        "Shared memory for PostgreSQL is verified when the database container starts",
    ));

    checks.push(match number(info, "ContainersRunning") {
        Some(0) => pass("HW-14", "No other container workload is running").observed("0 running"),
        Some(running) => warn(
            "HW-14",
            "Other containers share this daemon and consume the same resources",
        )
        .observed(format!("{running} running")),
        None => unverified("HW-14", false, "Running container count could not be read"),
    });
    checks.push(owned(
        "HW-15",
        INSTALL,
        "Image import and initialization overhead is computed from the confirmed plan",
    ));

    checks
}

// ------------------------------------------------------------- Network group --

fn network_checks(docker: &Docker) -> Vec<CheckResult> {
    let mut checks = Vec::new();

    let interfaces = host::interfaces().unwrap_or_default();
    let described = interfaces
        .iter()
        .take(4)
        .map(|interface| match interface.ipv4 {
            Some(address) => format!("{} {address}/{}", interface.name, interface.prefix),
            None => interface.name.clone(),
        })
        .collect::<Vec<_>>()
        .join(", ");
    checks.push(if interfaces.is_empty() {
        unverified("NET-01", false, "Network interfaces could not be enumerated")
    } else {
        pass("NET-01", "Network interfaces were enumerated").observed(described)
    });

    let ipv4 = interfaces.iter().filter(|i| i.ipv4.is_some()).count();
    checks.push(if ipv4 > 0 {
        pass("NET-02", "IPv4 addressing is available").observed(format!("{ipv4} IPv4 addresses"))
    } else {
        warn("NET-02", "No IPv4 address was found, so only loopback access is possible")
            .observed("0 IPv4 addresses")
    });

    checks.push(match docker.text(&["network", "ls", "--format", "{{.Driver}}"]) {
        Ok(listing) if listing.lines().any(|driver| driver.trim() == "bridge") => {
            pass("NET-03", "The bridge network driver is available")
        }
        Ok(listing) => warn("NET-03", "No bridge network driver was reported")
            .observed(listing.lines().count().to_string()),
        Err(_) => unverified("NET-03", false, "Docker network drivers could not be listed"),
    });

    checks.push(match network::existing_subnets(docker) {
        Ok(subnets) if subnets.is_empty() => {
            pass("NET-04", "Docker has no existing IPv4 subnets").observed("0 subnets")
        }
        Ok(subnets) => pass("NET-04", "Existing Docker subnets were listed").observed(
            subnets
                .iter()
                .take(4)
                .map(|subnet| subnet.to_string())
                .collect::<Vec<_>>()
                .join(", "),
        ),
        Err(_) => unverified("NET-04", false, "Existing Docker subnets could not be listed"),
    });

    let routes = host::routes().unwrap_or_default();
    checks.push(if routes.is_empty() {
        unverified("NET-05", false, "The host routing table could not be read")
    } else {
        pass("NET-05", "The host routing table was read").observed(format!("{} routes", routes.len()))
    });

    let vpn: Vec<&str> = interfaces
        .iter()
        .map(|interface| interface.name.as_str())
        .filter(|name| {
            let lowercase = name.to_ascii_lowercase();
            ["tun", "tap", "wg", "ppp", "utun", "ipsec", "wireguard"]
                .iter()
                .any(|prefix| lowercase.starts_with(*prefix))
        })
        .collect();
    checks.push(if vpn.is_empty() {
        pass("NET-06", "No VPN interface was detected").observed("none")
    } else {
        warn(
            "NET-06",
            "A VPN interface is present; confirm it does not route the factory OT range",
        )
        .observed(vpn.join(", "))
    });

    checks.push(match network::allocate(docker, None) {
        Ok(subnet) => pass("NET-07", "A private subnet with no overlap is available").observed(subnet.to_string()),
        Err(_) => stop(
            "NET-07",
            "No candidate subnet avoids every Docker network and host route",
        )
        .remediation("Enter a private subnet explicitly that does not overlap the factory network"),
    });

    checks.push(deferred(
        "NET-08",
        PROBE,
        "Docker internal DNS is verified by the consented probe container",
    ));

    checks.push(match TcpListener::bind((Ipv4Addr::LOCALHOST, 0)) {
        Ok(listener) => {
            let port = listener.local_addr().map(|address| address.port()).unwrap_or(0);
            drop(listener);
            pass("NET-09", "Loopback TCP bind is available").observed(format!("127.0.0.1:{port}"))
        }
        Err(_) => stop("NET-09", "The host cannot bind a loopback TCP port"),
    });

    let lan = interfaces
        .iter()
        .filter_map(|interface| interface.ipv4)
        .find(|address| !address.is_loopback());
    checks.push(match lan {
        Some(address) => pass("NET-10", "A LAN address is available for LAN access mode")
            .observed(address.to_string()),
        None => warn(
            "NET-10",
            "No non-loopback IPv4 address was found; only local-only mode is usable",
        ),
    });

    checks.push(match host::firewall_state() {
        Ok(Some(state)) => warn(
            "NET-11",
            "A host firewall is present; LAN access to published ports must be verified from another machine",
        )
        .observed(state),
        Ok(None) => unverified(
            "NET-11",
            false,
            "Firewall state is not readable without elevation; Docker manages the host rules for published ports",
        ),
        Err(_) => unverified("NET-11", false, "Firewall state could not be read"),
    });

    checks.push(owned(
        "NET-12",
        VERIFICATION,
        "Browser access to the published port is checked after the stack starts",
    ));

    let proxies: Vec<&str> = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"]
        .into_iter()
        .filter(|name| std::env::var_os(*name).is_some())
        .collect();
    checks.push(if proxies.is_empty() {
        pass("NET-13", "No proxy environment variable is set").observed("none")
    } else {
        warn("NET-13", "Proxy environment variables are set; values are not recorded")
            .observed(proxies.join(", "))
    });

    checks.push(deferred(
        "NET-14",
        PACKAGE,
        "Preflight does not contact a registry; an online-dependency package prepares its official pinned images only after plan confirmation",
    ));
    checks.push(owned(
        "NET-15",
        INSTALL,
        "The advertised endpoint is confirmed with the installation plan",
    ));
    checks.push(owned(
        "NET-16",
        VERIFICATION,
        "TLS certificate SANs are verified after the certificate is issued",
    ));
    checks.push(owned(
        "NET-17",
        VERIFICATION,
        "WebSocket upgrade is verified against the running stack",
    ));
    checks.push(owned(
        "NET-18",
        INSTALL,
        "No OT network was specified in the plan; PLC reachability is verified per deployment",
    ));

    checks
}

// ------------------------------------------------------------- Package group --

fn package_checks(package: &Path) -> Vec<CheckResult> {
    let mut checks = Vec::new();

    checks.push(match package_kind(package) {
        Ok(PackageKind::Archive(size)) => {
            pass("PKG-01", "The distribution archive is a readable regular file")
                .observed(format!("{size} bytes"))
        }
        Ok(PackageKind::Directory) => {
            pass("PKG-01", "The package is an extracted distribution directory")
                .observed(package.display().to_string())
        }
        Err(reason) => stop("PKG-01", reason).observed(package.display().to_string()),
    });

    checks.push(owned(
        "PKG-02",
        PACKAGE,
        "The manifest schema is validated by package verification",
    ));
    checks.push(owned(
        "PKG-03",
        PACKAGE,
        "File checksums are verified by package verification before any image is imported",
    ));
    checks.push(owned(
        "PKG-04",
        PACKAGE,
        "Bootstrap architecture is validated by package verification",
    ));
    checks.push(owned(
        "PKG-05",
        PACKAGE,
        "Image archive integrity is validated by package verification",
    ));
    checks.push(owned(
        "PKG-06",
        PACKAGE,
        "Every image platform is validated as linux/amd64 by package verification",
    ));
    checks.push(owned(
        "PKG-07",
        PACKAGE,
        "Image IDs and digests are compared with the manifest by package verification",
    ));
    checks.push(owned(
        "PKG-08",
        PACKAGE,
        "Required services are checked against the service catalog",
    ));
    checks.push(owned(
        "PKG-09",
        PACKAGE,
        "The configuration template is validated for unresolved variables",
    ));
    checks.push(owned(
        "PKG-10",
        PACKAGE,
        "Package version and commit are read from the verified manifest",
    ));
    checks.push(owned(
        "PKG-11",
        INSTALL,
        "Existing installation discovery is a separate read-only registry step; a new package never replaces an existing installation",
    ));
    checks.push(owned(
        "PKG-12",
        PACKAGE,
        "Package completeness and pinned identities are validated by package verification",
    ));

    checks
}

// ----------------------------------------------------------------- helpers --

fn parse_version(text: &str) -> Option<(u64, u64)> {
    let text = text.trim();
    let mut parts = text
        .split(|c: char| !c.is_ascii_digit() && c != '.')
        .next()
        .unwrap_or_default()
        .split('.');
    let major = parts.next()?.parse::<u64>().ok()?;
    let minor = parts.next().and_then(|minor| minor.parse::<u64>().ok()).unwrap_or(0);
    Some((major, minor))
}

fn version_at_least(actual: &str, minimum: &str) -> bool {
    let parse = |text: &str| -> Vec<u64> {
        text.split('.')
            .map(|part| part.parse::<u64>().unwrap_or(0))
            .collect()
    };
    let actual = parse(actual);
    let minimum = parse(minimum);
    if actual.is_empty() || actual.iter().all(|part| *part == 0) {
        return false;
    }
    actual >= minimum
}

fn gib(bytes: u64) -> String {
    format!("{:.1} GiB", bytes as f64 / GIB as f64)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn result(status: Status, required: bool) -> CheckResult {
        CheckResult::new("T-01", status, required, STATIC, "test")
    }

    #[test]
    fn serializes_status_as_stable_upper_snake() {
        assert_eq!(
            serde_json::to_string(&result(Status::FixAvailable, true)).unwrap().contains("\"FIX_AVAILABLE\""),
            true
        );
        assert_eq!(Status::NotVerified.as_str(), "NOT_VERIFIED");
        assert_eq!(Status::FixAvailable.label(), "FIX AVAILABLE");
        assert_eq!(Status::Blocked.to_string(), "BLOCKED");
    }

    #[test]
    fn round_trips_a_result() {
        let check = CheckResult::new("OS-01", Status::Pass, true, STATIC, "ok")
            .observed("linux")
            .expected("linux")
            .remediation("none")
            .details("policy");
        let json = serde_json::to_string(&check).unwrap();
        let parsed: CheckResult = serde_json::from_str(&json).unwrap();
        assert_eq!(parsed.check_id, "OS-01");
        assert_eq!(parsed.status, Status::Pass);
        assert_eq!(parsed.observed.as_deref(), Some("linux"));
        assert!(parsed.measured_at.is_some());
    }

    #[test]
    fn blockers_only_stop_install() {
        assert!(!blocked(&[]));
        assert!(!blocked(&[result(Status::Pass, true), result(Status::Warning, true)]));
        assert!(!blocked(&[result(Status::NotVerified, false)]));
        assert!(blocked(&[result(Status::Blocked, false)]));
        assert!(blocked(&[result(Status::NotVerified, true)]));
        assert!(blocked(&[result(Status::Skipped, true)]));
        assert!(blocked(&[result(Status::FixAvailable, true)]));
    }

    #[test]
    fn owned_evidence_never_blocks_on_its_own() {
        let check = owned("DK-15", PROBE, "probe owns this");
        assert_eq!(check.status, Status::NotVerified);
        assert!(!check.required);
        assert!(check.measured_at.is_none());
        assert!(!blocked(&[check]));
    }

    #[test]
    fn parses_engine_and_compose_versions() {
        assert_eq!(parse_version("2.29.7"), Some((2, 29)));
        assert_eq!(parse_version("27.5.1"), Some((27, 5)));
        assert_eq!(parse_version("2.29.7-desktop.1"), Some((2, 29)));
        assert_eq!(parse_version("nonsense"), None);
        assert_eq!(parse_version(""), None);
    }

    #[test]
    fn compares_distribution_versions() {
        assert!(version_at_least("22.04", "20.04"));
        assert!(version_at_least("12", "11"));
        assert!(!version_at_least("18.04", "20.04"));
        assert!(!version_at_least("", "9"));
        assert!(!version_at_least("0", "9"));
    }

    #[test]
    fn classifies_windows_build() {
        let release = host::OsRelease {
            id: "windows".into(),
            version_id: "10.0.22631".into(),
            pretty_name: "Windows 11 Pro".into(),
            architecture: "x86_64".into(),
        };
        assert_eq!(classify_os_release(&release).status, Status::Pass);

        let old = host::OsRelease {
            version_id: "10.0.17763".into(),
            ..release.clone()
        };
        assert_eq!(classify_os_release(&old).status, Status::Warning);

        let unknown = host::OsRelease {
            version_id: "10".into(),
            ..release
        };
        assert_eq!(classify_os_release(&unknown).status, Status::NotVerified);
    }

    #[test]
    fn classifies_linux_release_against_the_tested_list() {
        let supported = host::OsRelease {
            id: "ubuntu".into(),
            version_id: "24.04".into(),
            pretty_name: "Ubuntu 24.04 LTS".into(),
            architecture: "x86_64".into(),
        };
        assert_eq!(classify_os_release(&supported).status, Status::Pass);

        let old = host::OsRelease {
            version_id: "16.04".into(),
            ..supported
        };
        assert_eq!(classify_os_release(&old).status, Status::Warning);

        let unlisted = host::OsRelease {
            id: "alpine".into(),
            version_id: "3.20".into(),
            pretty_name: "Alpine Linux".into(),
            architecture: "x86_64".into(),
        };
        assert_eq!(classify_os_release(&unlisted).status, Status::Warning);
    }

    #[test]
    fn accepts_archive_and_directory_packages() {
        let base = std::env::temp_dir().join(format!("factorix-pkg-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        let archive = base.join("package.zip");
        fs::write(&archive, b"not really a zip").unwrap();
        assert!(matches!(package_kind(&archive), Ok(PackageKind::Archive(16))));
        assert!(matches!(package_kind(&base), Ok(PackageKind::Directory)));

        let empty = base.join("empty.zip");
        fs::write(&empty, b"").unwrap();
        assert!(package_kind(&empty).is_err());
        assert!(package_kind(&base.join("missing.zip")).is_err());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn formats_bytes_as_gib() {
        assert_eq!(gib(8 * GIB), "8.0 GiB");
        assert_eq!(gib(0), "0.0 GiB");
    }
}
