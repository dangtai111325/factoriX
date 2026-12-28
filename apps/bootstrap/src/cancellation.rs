//! Per-attempt cooperative cancellation for the local web console.
//! The provisioning UUID identifies persistent resources and is reused on resume.
//! A random, server-issued operation ID identifies exactly one dispatch instead.
use anyhow::{ensure, Result};
use std::collections::BTreeMap;
use std::sync::{Mutex, OnceLock};
use uuid::Uuid;

struct Window {
    id: String,
    requested: bool,
    open: bool,
}

fn windows() -> &'static Mutex<BTreeMap<Uuid, Window>> {
    static WINDOWS: OnceLock<Mutex<BTreeMap<Uuid, Window>>> = OnceLock::new();
    WINDOWS.get_or_init(|| Mutex::new(BTreeMap::new()))
}

pub struct Attempt(Uuid);

impl Attempt {
    pub fn start(instance: Uuid, id: &str) -> Result<Self> {
        ensure!(!id.is_empty(), "Missing operation identity");
        let mut active = windows().lock().map_err(|_| anyhow::anyhow!("Cancellation unavailable"))?;
        ensure!(!active.contains_key(&instance), "Another setup attempt is active");
        active.insert(instance, Window { id: id.to_owned(), requested: false, open: true });
        Ok(Self(instance))
    }
}

impl Drop for Attempt {
    fn drop(&mut self) {
        if let Ok(mut active) = windows().lock() {
            active.remove(&self.0);
        }
    }
}

pub fn request(instance: Uuid, id: &str) -> bool {
    let Ok(mut active) = windows().lock() else { return false };
    let Some(window) = active.get_mut(&instance) else { return false };
    if window.id != id || !window.open {
        return false;
    }
    window.requested = true;
    true
}

/// Consuming a request and closing the final window are one atomic operation.
pub fn boundary(instance: Uuid, last: bool) -> Result<bool> {
    let mut active = windows().lock().map_err(|_| anyhow::anyhow!("Cancellation unavailable"))?;
    let Some(window) = active.get_mut(&instance) else { return Ok(false) };
    if !window.open {
        return Ok(false);
    }
    if last || window.requested {
        window.open = false;
    }
    Ok(window.requested)
}

#[derive(Debug)]
pub struct Cancelled;
impl std::fmt::Display for Cancelled {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Installation cancelled at a safe boundary. Resume with the same package or remove its owned resources.")
    }
}
impl std::error::Error for Cancelled {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_late_or_cross_instance_request_never_cancels_a_retry() -> Result<()> {
        let instance = Uuid::new_v4();
        let first = Attempt::start(instance, "a")?;
        assert!(Attempt::start(instance, "b").is_err());
        assert!(!request(Uuid::new_v4(), "a"));
        assert!(!boundary(instance, false)?);
        assert!(!boundary(instance, true)?);
        assert!(!request(instance, "a"));
        drop(first);
        assert!(!request(instance, "a"));
        let second = Attempt::start(instance, "b")?;
        assert!(!request(instance, "a"));
        assert!(!boundary(instance, false)?);
        assert!(request(instance, "b"));
        assert!(boundary(instance, true)?);
        assert!(!request(instance, "b"));
        drop(second);
        Ok(())
    }

    #[test]
    fn teardown_discards_an_unconsumed_request() -> Result<()> {
        let instance = Uuid::new_v4();
        let first = Attempt::start(instance, "a")?;
        assert!(request(instance, "a"));
        drop(first);
        let _retry = Attempt::start(instance, "b")?;
        assert!(!boundary(instance, true)?);
        Ok(())
    }
}
