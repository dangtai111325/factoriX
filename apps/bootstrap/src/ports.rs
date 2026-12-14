//! Typed TCP port allocation for a new installation.
//!
//! A port is only reported as free when a real bind on the requested address
//! succeeds, so a published container port, a listener on the wildcard address
//! and a Windows excluded range are all detected without sending an HTTP
//! request to guess what owns the port. The allocator never leaves the approved
//! search range and never stops another application to take a port back.

use crate::{docker::Docker, host};
use anyhow::{anyhow, ensure, Result};
use std::{
    net::{Ipv4Addr, TcpListener},
    ops::RangeInclusive,
};

/// Ports below this need elevation, which the installer never performs.
pub const MIN_USER_PORT: u16 = 1024;

/// Choose a host port for `bind`.
///
/// `preferred` is tried first when it is a valid user port; otherwise the range is
/// scanned in order. `exclude` keeps the two listeners of one deployment apart
/// (HTTP never steals the HTTPS port). When nothing is free the caller gets an
/// error so the operator can choose explicitly — the allocator never picks a
/// port outside the approved range.
pub fn allocate(
    docker: &Docker,
    bind: Ipv4Addr,
    preferred: Option<u16>,
    range: RangeInclusive<u16>,
    exclude: Option<u16>,
) -> Result<u16> {
    validate(bind, preferred, &range, exclude)?;
    let bindings = published_bindings(docker);
    let reserved = host::reserved_port_ranges().unwrap_or_default();
    let chosen = choose(preferred, &range, exclude, |port| {
        !published_on(&bindings, bind, port)
            && !reserved
                .iter()
                .any(|(start, end)| (*start..=*end).contains(&port))
            && bind_available(bind, port)
    });
    chosen.ok_or_else(|| {
        let listeners = host::tcp_listeners()
            .map(|listeners| listeners.len())
            .unwrap_or(0);
        anyhow!(
            "No free TCP port on {bind} in {}-{} (host listens on {listeners} TCP ports); choose a port manually",
            range.start(),
            range.end()
        )
    })
}

/// True when this process can bind `bind:port` right now.
///
/// The listener is dropped immediately; nothing is served and no state is kept.
fn bind_available(bind: Ipv4Addr, port: u16) -> bool {
    match TcpListener::bind((bind, port)) {
        Ok(listener) => {
            drop(listener);
            true
        }
        Err(_) => false,
    }
}

fn validate(
    bind: Ipv4Addr,
    preferred: Option<u16>,
    range: &RangeInclusive<u16>,
    exclude: Option<u16>,
) -> Result<()> {
    ensure!(
        !bind.is_unspecified() && !bind.is_multicast() && !bind.is_broadcast(),
        "Bind address must be loopback or one specific host address"
    );
    ensure!(
        range.start() <= range.end(),
        "Port search range is empty or inverted"
    );
    ensure!(
        *range.start() >= MIN_USER_PORT,
        "Port search range must start at {MIN_USER_PORT} or above; privileged ports require elevation"
    );
    if let Some(port) = preferred {
        ensure!(
            port >= MIN_USER_PORT,
            "Requested port {port} is privileged; Setup never elevates to bind it"
        );
        ensure!(
            Some(port) != exclude,
            "HTTP and HTTPS cannot share the requested port {port}"
        );
    }
    Ok(())
}

fn choose(
    preferred: Option<u16>,
    range: &RangeInclusive<u16>,
    exclude: Option<u16>,
    mut available: impl FnMut(u16) -> bool,
) -> Option<u16> {
    if let Some(port) = preferred {
        if Some(port) != exclude && available(port) {
            return Some(port);
        }
    }
    range
        .clone()
        .filter(|port| Some(*port) != exclude && Some(*port) != preferred)
        .find(|port| available(*port))
}

/// Host bindings of running containers, as `(address, port)` pairs.
///
/// `None` means the container publishes on every address, which conflicts with
/// any bind address. IPv6 publications are treated the same way because Docker
/// commonly publishes both families for one mapping.
fn published_bindings(docker: &Docker) -> Vec<(Option<Ipv4Addr>, u16)> {
    let listing = docker
        .text(&["ps", "--format", "{{.Ports}}"])
        .unwrap_or_default();
    parse_published(&listing)
}

pub(super) fn parse_published(text: &str) -> Vec<(Option<Ipv4Addr>, u16)> {
    let mut bindings = Vec::new();
    for mapping in text.split(',') {
        let Some(left) = mapping.split("->").next() else {
            continue;
        };
        let left = left.trim();
        if left.is_empty() {
            continue;
        }
        let (address, ports) = if let Some(tail) = left.strip_prefix('[') {
            let Some((_, after)) = tail.split_once(']') else {
                continue;
            };
            let Some(ports) = after.strip_prefix(':') else {
                continue;
            };
            (None, ports)
        } else if let Some((address, ports)) = left.rsplit_once(':') {
            (
                address
                    .parse::<Ipv4Addr>()
                    .ok()
                    .filter(|address| !address.is_unspecified()),
                ports,
            )
        } else {
            continue;
        };
        for port in parse_port_spec(ports) {
            if !bindings.contains(&(address, port)) {
                bindings.push((address, port));
            }
        }
    }
    bindings
}

fn parse_port_spec(spec: &str) -> Vec<u16> {
    let spec = spec.trim();
    if let Some((start, end)) = spec.split_once('-') {
        let (Ok(start), Ok(end)) = (start.parse::<u16>(), end.parse::<u16>()) else {
            return Vec::new();
        };
        if end < start {
            return Vec::new();
        }
        // A published range can be large; keep the scan bounded and truthful.
        return (start..=end).take(512).collect();
    }
    spec.parse::<u16>()
        .map(|port| vec![port])
        .unwrap_or_default()
}

fn published_on(bindings: &[(Option<Ipv4Addr>, u16)], bind: Ipv4Addr, port: u16) -> bool {
    bindings.iter().any(|(address, published)| {
        *published == port && address.map_or(true, |address| address == bind)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prefers_the_requested_port_when_free() {
        let picked = choose(Some(8080), &(8080..=8089), None, |_| true);
        assert_eq!(picked, Some(8080));
    }

    #[test]
    fn falls_forward_when_the_requested_port_is_taken() {
        let picked = choose(Some(8080), &(8080..=8082), None, |port| port != 8080);
        assert_eq!(picked, Some(8081));
    }

    #[test]
    fn never_returns_the_excluded_port() {
        assert_eq!(
            choose(None, &(8443..=8445), Some(8443), |_| true),
            Some(8444)
        );
        assert_eq!(choose(None, &(8443..=8443), Some(8443), |_| true), None);
    }

    #[test]
    fn reports_exhaustion_instead_of_leaving_the_range() {
        assert_eq!(choose(None, &(8080..=8081), None, |_| false), None);
    }

    #[test]
    fn rejects_unsafe_or_invalid_ranges() {
        let local = Ipv4Addr::LOCALHOST;
        assert!(validate(local, None, &(80..=90), None).is_err());
        assert!(validate(local, None, &(9000..=8000), None).is_err());
        assert!(validate(local, None, &(0..=10), None).is_err());
        assert!(validate(Ipv4Addr::UNSPECIFIED, None, &(8080..=8089), None).is_err());
        assert!(validate(local, Some(9000), &(8080..=8089), None).is_ok());
        assert!(validate(local, Some(80), &(8080..=8089), None).is_err());
        assert!(validate(local, Some(8080), &(8080..=8089), None).is_ok());
    }

    #[test]
    fn rejects_a_requested_port_shared_by_both_listeners() {
        let conflict =
            validate(Ipv4Addr::LOCALHOST, Some(8443), &(8443..=8443), Some(8443)).unwrap_err();
        assert!(conflict.to_string().contains("share"));
    }

    #[test]
    fn parses_published_container_ports() {
        let text = "0.0.0.0:8080->8080/tcp, [::]:8080->8080/tcp, 127.0.0.1:8443->8443/tcp, 0.0.0.0:8000-8002->8000-8002/tcp";
        let bindings = parse_published(text);
        assert!(bindings.contains(&(None, 8080)));
        assert!(bindings.contains(&(Some(Ipv4Addr::new(127, 0, 0, 1)), 8443)));
        assert!(bindings.contains(&(None, 8001)));
        assert!(!bindings.contains(&(Some(Ipv4Addr::new(127, 0, 0, 1)), 8080)));
    }

    #[test]
    fn wildcard_publications_block_every_address() {
        let bindings = vec![(None, 8080), (Some(Ipv4Addr::new(10, 0, 0, 5)), 8443)];
        assert!(published_on(&bindings, Ipv4Addr::LOCALHOST, 8080));
        assert!(published_on(&bindings, Ipv4Addr::new(10, 0, 0, 5), 8443));
        assert!(!published_on(&bindings, Ipv4Addr::LOCALHOST, 8443));
    }

    #[test]
    fn parses_unbracketed_ipv6_publications() {
        let bindings = parse_published(":::8080->8080/tcp");
        assert_eq!(bindings, vec![(None, 8080)]);
    }

    #[test]
    fn ignores_unparsable_mappings() {
        assert!(parse_published("").is_empty());
        assert!(parse_published("nonsense").is_empty());
        assert!(parse_published("0.0.0.0:abc->abc/tcp").is_empty());
        assert!(parse_published("0.0.0.0:9000-8000->9000-8000/tcp").is_empty());
    }
}
