//! Private subnet allocation for the installation's Docker network.
//!
//! The allocator reads the subnets Docker already uses and the host's own
//! routes before choosing anything, so a FactoriX bridge can never shadow a
//! factory network (the classic `172.18.0.0/16` PLC collision) and a requested
//! subnet can never overlap an existing Docker network or host route. Global
//! Docker address pools and the host routing table are never modified.
//!
//! Any overlap is rejected, including an exact match with an existing network:
//! a fresh installation must not reuse a subnet it did not create in this
//! operation. Repair only allocates when its own network is missing, so no
//! reuse exception is needed.

use crate::{docker::Docker, host};
use anyhow::{bail, ensure, Context, Result};
use ipnet::Ipv4Net;
use serde_json::Value;
use std::net::Ipv4Addr;

/// Default candidate pool, sliced into `/24` networks.
const POOL_SECOND: u8 = 90;
/// Candidate prefix: a `/24` holds the four FactoriX services comfortably.
const CANDIDATE_PREFIX: u8 = 24;
/// Upper bound on how many candidates are inspected.
const MAX_CANDIDATES: u16 = 256;

/// One Docker network as far as subnet allocation is concerned.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(super) struct Network {
    pub name: String,
    pub subnets: Vec<Ipv4Net>,
}

/// The candidate pool reported to the operator: `10.90.0.0/16`.
pub fn pool() -> Ipv4Net {
    Ipv4Net::new(Ipv4Addr::new(10, POOL_SECOND, 0, 0), 16)
        .expect("the built-in candidate pool is a valid /16")
}

/// Choose the installation's private IPv4 subnet.
///
/// `requested` is an explicit Advanced-mode choice: it is validated and, when
/// it overlaps existing Docker or host routing, rejected with the conflicting
/// prefix rather than silently replaced. Without a request the default pool is
/// scanned in order.
pub fn allocate(docker: &Docker, requested: Option<&str>) -> Result<Ipv4Net> {
    let existing = existing_networks(docker)?;
    let routes = host::routes().unwrap_or_default();
    match requested.map(str::trim).filter(|text| !text.is_empty()) {
        Some(text) => {
            let net: Ipv4Net = text
                .parse()
                .with_context(|| format!("'{text}' is not a valid IPv4 subnet"))?;
            validate(&net)?;
            if let Some(conflict) = conflicts(&net, &existing, &routes) {
                bail!(
                    "Subnet {net} overlaps {conflict}; FactoriX does not change existing Docker networks or host routes, so choose another subnet"
                );
            }
            Ok(net)
        }
        None => candidates()
            .into_iter()
            .find(|net| conflicts(net, &existing, &routes).is_none())
            .ok_or_else(|| {
                anyhow::anyhow!(
                    "No free /24 in the default pool {} avoids every Docker network and host route; enter a subnet explicitly",
                    pool()
                )
            }),
    }
}

/// Subnets already claimed by Docker networks on this daemon.
pub fn existing_subnets(docker: &Docker) -> Result<Vec<Ipv4Net>> {
    Ok(subnets_of(&existing_networks(docker)?))
}

fn existing_networks(docker: &Docker) -> Result<Vec<Network>> {
    let listing = docker.text(&["network", "ls", "--format", "{{.ID}}"])?;
    let ids: Vec<&str> = listing
        .lines()
        .map(str::trim)
        .filter(|id| !id.is_empty())
        .collect();
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    let mut args = vec!["network", "inspect"];
    args.extend(ids.iter().copied());
    let document = docker.json(&args)?;
    Ok(parse_networks(&document))
}

fn subnets_of(networks: &[Network]) -> Vec<Ipv4Net> {
    let mut subnets = Vec::new();
    for network in networks {
        for subnet in &network.subnets {
            if !subnets.contains(subnet) {
                subnets.push(*subnet);
            }
        }
    }
    subnets
}

pub(super) fn parse_networks(document: &Value) -> Vec<Network> {
    let mut networks = Vec::new();
    let Some(entries) = document.as_array() else {
        return networks;
    };
    for entry in entries {
        let name = entry
            .get("Name")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let mut subnets = Vec::new();
        if let Some(config) = entry
            .get("IPAM")
            .and_then(|ipam| ipam.get("Config"))
            .and_then(Value::as_array)
        {
            for address in config {
                let Some(subnet) = address.get("Subnet").and_then(Value::as_str) else {
                    continue;
                };
                let Ok(subnet) = subnet.trim().parse::<Ipv4Net>() else {
                    continue;
                };
                let subnet = subnet.trunc();
                if !subnets.contains(&subnet) {
                    subnets.push(subnet);
                }
            }
        }
        networks.push(Network { name, subnets });
    }
    networks
}

fn validate(net: &Ipv4Net) -> Result<()> {
    ensure!(
        (16..=28).contains(&net.prefix_len()),
        "Subnet {net} must use a prefix between /16 and /28"
    );
    ensure!(
        net.addr() == net.network(),
        "Subnet {net} must be a network address such as 10.90.4.0/24"
    );
    ensure!(
        net.network().is_private(),
        "Subnet {net} must be a private IPv4 range (10.0.0.0/8, 172.16.0.0/12 or 192.168.0.0/16)"
    );
    Ok(())
}

/// Describe the first thing `net` would collide with, if any.
///
/// Every overlap is a conflict, including an exact subnet already used by a
/// Docker network, whatever its name or labels.
pub(super) fn conflicts(net: &Ipv4Net, existing: &[Network], routes: &[Ipv4Net]) -> Option<String> {
    for network in existing {
        for subnet in &network.subnets {
            if overlaps(net, subnet) {
                return Some(format!(
                    "the existing Docker network {} ({subnet})",
                    network.name
                ));
            }
        }
    }
    for route in routes {
        if overlaps(net, route) {
            return Some(format!("the host route {route}"));
        }
    }
    None
}

pub(super) fn overlaps(left: &Ipv4Net, right: &Ipv4Net) -> bool {
    let left = (u32::from(left.network()), u32::from(left.broadcast()));
    let right = (u32::from(right.network()), u32::from(right.broadcast()));
    left.0 <= right.1 && right.0 <= left.1
}

fn candidates() -> Vec<Ipv4Net> {
    (0..MAX_CANDIDATES)
        .filter_map(|index| {
            Ipv4Net::new(
                Ipv4Addr::new(10, POOL_SECOND, index as u8, 0),
                CANDIDATE_PREFIX,
            )
            .ok()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn net(text: &str) -> Ipv4Net {
        text.parse().unwrap()
    }

    fn docker_net(name: &str, subnet: &str) -> Network {
        Network {
            name: name.to_string(),
            subnets: vec![net(subnet)],
        }
    }

    #[test]
    fn pool_is_a_private_slash_16() {
        assert_eq!(pool(), net("10.90.0.0/16"));
        assert!(pool().network().is_private());
    }

    #[test]
    fn candidates_are_private_slash_24_networks() {
        let candidates = candidates();
        assert_eq!(candidates.len(), MAX_CANDIDATES as usize);
        assert_eq!(candidates[0], net("10.90.0.0/24"));
        assert_eq!(candidates[1], net("10.90.1.0/24"));
        assert!(candidates.iter().all(|net| net.prefix_len() == 24));
        assert!(candidates.iter().all(|net| net.network().is_private()));
        assert!(candidates.iter().all(|net| overlaps(&pool(), net)));
    }

    #[test]
    fn detects_overlap_including_containment() {
        assert!(overlaps(&net("10.90.0.0/24"), &net("10.90.0.0/24")));
        assert!(overlaps(&net("10.90.0.0/16"), &net("10.90.7.0/24")));
        assert!(overlaps(&net("10.90.7.0/24"), &net("10.0.0.0/8")));
        assert!(!overlaps(&net("10.90.0.0/24"), &net("10.90.1.0/24")));
        assert!(!overlaps(&net("10.90.0.0/24"), &net("192.168.1.0/24")));
    }

    #[test]
    fn validates_requested_subnets() {
        assert!(validate(&net("10.90.4.0/24")).is_ok());
        assert!(validate(&net("192.168.77.0/28")).is_ok());
        assert!(validate(&net("8.8.8.0/24")).is_err());
        assert!(validate(&net("127.0.0.0/24")).is_err());
        assert!(validate(&net("10.90.4.5/24")).is_err());
        assert!(validate(&net("10.90.0.0/8")).is_err());
        assert!(validate(&net("10.90.0.0/30")).is_err());
    }

    #[test]
    fn reports_the_conflicting_prefix() {
        let existing = vec![docker_net("bridge", "172.17.0.0/16")];
        let routes = vec![net("192.168.10.0/24")];
        assert!(conflicts(&net("10.90.0.0/24"), &existing, &routes).is_none());

        let docker_conflict = conflicts(&net("172.17.5.0/24"), &existing, &routes).unwrap();
        assert!(docker_conflict.contains("bridge"));
        assert!(docker_conflict.contains("172.17.0.0/16"));

        let route_conflict = conflicts(&net("192.168.10.0/25"), &existing, &routes).unwrap();
        assert!(route_conflict.contains("192.168.10.0/24"));
    }

    #[test]
    fn rejects_every_overlap_even_on_the_exact_subnet() {
        let exact = vec![docker_net("factorix-7d9a1234", "10.90.4.0/24")];
        assert!(conflicts(&net("10.90.4.0/24"), &exact, &[]).is_some());

        let labelled = vec![docker_net("plc-lan", "10.90.4.0/24")];
        assert!(conflicts(&net("10.90.4.0/24"), &labelled, &[]).is_some());

        let wider = vec![docker_net("factory", "10.90.0.0/16")];
        assert!(conflicts(&net("10.90.4.0/24"), &wider, &[]).is_some());
    }

    #[test]
    fn skips_candidates_that_collide_with_a_host_route() {
        let existing = vec![docker_net("bridge", "172.17.0.0/16")];
        let routes = vec![net("10.90.0.0/24"), net("10.90.1.0/24")];
        let chosen = candidates()
            .into_iter()
            .find(|net| conflicts(net, &existing, &routes).is_none())
            .unwrap();
        assert_eq!(chosen, net("10.90.2.0/24"));
    }

    #[test]
    fn parses_docker_network_inspect() {
        let document = serde_json::json!([
            {"Name": "bridge", "IPAM": {"Config": [{"Subnet": "172.17.0.0/16"}]}},
            {"Name": "host", "IPAM": {"Config": []}},
            {"Name": "ipv6only", "IPAM": {"Config": [{"Subnet": "fd00::/64"}]}},
            {"Name": "dup", "IPAM": {"Config": [{"Subnet": "172.17.0.0/16"}]}},
            {"Name": "nulled", "IPAM": null},
            {"Name": "factorix-demo", "Labels": {"com.factorix.instance": "7d9a"}, "IPAM": {"Config": [{"Subnet": "10.90.9.0/24"}]}}
        ]);
        let networks = parse_networks(&document);
        assert_eq!(networks.len(), 6);
        assert_eq!(
            subnets_of(&networks),
            vec![net("172.17.0.0/16"), net("10.90.9.0/24")]
        );
        assert_eq!(networks[5].name, "factorix-demo");
    }
}
