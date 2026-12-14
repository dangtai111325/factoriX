use crate::{docker::Docker, network, ports};
use anyhow::{ensure, Result};
use clap::ValueEnum;
use ipnet::Ipv4Net;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::net::Ipv4Addr;
use uuid::Uuid;

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Deserialize, Serialize, ValueEnum)]
#[serde(rename_all = "snake_case")]
#[value(rename_all = "snake_case")]
pub enum AccessMode {
    #[default]
    LocalOnly,
    LanHttps,
    LanHttpAdvanced,
}

#[derive(Clone, Debug, Eq, PartialEq, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Settings {
    pub schema_version: u32,
    pub label: String,
    pub access_mode: AccessMode,
    pub http_port: Option<u16>,
    pub https_port: Option<u16>,
    pub lan_host: Option<String>,
    pub lan_ip: Option<Ipv4Addr>,
    pub subnet: Option<String>,
    pub restart_policy: String,
    pub allow_lan_http_demo_ack: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            schema_version: 1,
            label: "FactoriX Demo".into(),
            access_mode: AccessMode::LocalOnly,
            http_port: None,
            https_port: None,
            lan_host: None,
            lan_ip: None,
            subnet: None,
            restart_policy: "unless-stopped".into(),
            allow_lan_http_demo_ack: false,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    pub id: Uuid,
    pub project: String,
    pub settings: Settings,
    pub http_bind: String,
    pub https_bind: String,
    pub http_port: u16,
    pub https_port: u16,
    pub url: String,
    pub subnet: Ipv4Net,
    pub daemon_id: String,
    pub package_sha256: String,
}
impl Plan {
    pub fn new(docker: &Docker, settings: Settings, package_sha256: String) -> Result<Self> {
        ensure!(
            settings.schema_version == 1
                && !settings.label.trim().is_empty()
                && settings.label.chars().count() <= 120
                && !settings.label.chars().any(char::is_control),
            "Invalid installation settings or name"
        );
        ensure!(
            matches!(settings.restart_policy.as_str(), "unless-stopped" | "no"),
            "Invalid restart policy"
        );
        let local = Ipv4Addr::LOCALHOST;
        let (http, https, host) = match settings.access_mode {
            AccessMode::LocalOnly => (local, local, local.to_string()),
            mode => {
                let ip = settings
                    .lan_ip
                    .ok_or_else(|| anyhow::anyhow!("Select a specific LAN IPv4 address"))?;
                ensure!(
                    !ip.is_unspecified()
                        && !ip.is_loopback()
                        && !ip.is_multicast()
                        && !ip.is_broadcast(),
                    "Select a usable non-loopback LAN interface"
                );
                ensure!(
                    mode != AccessMode::LanHttpAdvanced || settings.allow_lan_http_demo_ack,
                    "Plaintext LAN requires explicit demo-only acknowledgement"
                );
                let host = settings.lan_host.as_deref().unwrap_or("");
                ensure!(
                    valid_host(host),
                    "Enter a valid IPv4 address or DNS hostname without a port"
                );
                if let Ok(host_ip) = host.parse::<Ipv4Addr>() {
                    ensure!(host_ip == ip, "LAN host IPv4 must match selected interface");
                }
                (
                    if mode == AccessMode::LanHttpAdvanced {
                        ip
                    } else {
                        local
                    },
                    ip,
                    host.to_owned(),
                )
            }
        };
        let hp = ports::allocate(docker, http, settings.http_port, 8080..=8179, None)?;
        let sp = ports::allocate(docker, https, settings.https_port, 8443..=8542, Some(hp))?;
        let url = if settings.access_mode == AccessMode::LanHttps {
            format!("https://{host}:{sp}")
        } else {
            format!("http://{host}:{hp}")
        };
        let subnet = network::allocate(docker, settings.subnet.as_deref())?;
        let id = Uuid::new_v4();
        Ok(Self {
            id,
            project: format!("factorix-{}", id.simple()),
            settings,
            http_bind: http.to_string(),
            https_bind: https.to_string(),
            http_port: hp,
            https_port: sp,
            url,
            subnet,
            daemon_id: docker.id.clone(),
            package_sha256,
        })
    }
    pub fn fingerprint(&self) -> Result<String> {
        Ok(hex::encode(Sha256::digest(serde_json::to_vec(self)?)))
    }
    pub fn recheck(&self, d: &Docker) -> Result<()> {
        d.check_identity()?;
        ensure!(
            d.id == self.daemon_id,
            "Confirmed plan belongs to another Docker daemon"
        );
        let http = ports::allocate(
            d,
            self.http_bind.parse()?,
            Some(self.http_port),
            self.http_port..=self.http_port,
            None,
        )?;
        let https = ports::allocate(
            d,
            self.https_bind.parse()?,
            Some(self.https_port),
            self.https_port..=self.https_port,
            Some(http),
        )?;
        ensure!(
            http == self.http_port && https == self.https_port,
            "Port mapping changed; review a new plan"
        );
        network::allocate(d, Some(&self.subnet.to_string()))?;
        Ok(())
    }
}
fn valid_host(host: &str) -> bool {
    host.len() <= 253
        && !host.is_empty()
        && host.split('.').all(|part| {
            let b = part.as_bytes();
            !b.is_empty()
                && b.len() <= 63
                && b[0].is_ascii_alphanumeric()
                && b[b.len() - 1].is_ascii_alphanumeric()
                && b.iter().all(|c| c.is_ascii_alphanumeric() || *c == b'-')
        })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn validates_host_without_url_injection() {
        for h in ["factory.local", "10.1.2.3", "factory-1"] {
            assert!(valid_host(h));
        }
        for h in [
            "",
            "https://factory",
            "name:8080",
            "x\ny",
            "host.extra.",
            "a..b",
            "-x",
        ] {
            assert!(!valid_host(h));
        }
    }
}
