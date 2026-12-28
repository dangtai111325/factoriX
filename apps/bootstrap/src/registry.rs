use crate::{configuration::Plan, host};
use anyhow::{ensure, Context, Result};
use fs2::FileExt;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::{
    fs::{self, File, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
};
use uuid::Uuid;

pub struct Registry {
    pub root: PathBuf,
}
/// Durable single-slot journal used by the app-only update transaction.
pub const UPDATE_JOURNAL_FILE: &str = "update-state.json";
#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Installation {
    pub schema_version: u32,
    pub plan: Plan,
    pub release_version: String,
    pub compose_sha256: String,
    pub env_sha256: String,
    pub manifest_sha256: String,
    pub state: String,
}
impl Registry {
    pub fn open() -> Result<Self> {
        Ok(Self {
            root: host::managed_root_path()?,
        })
    }
    pub fn init(&self) -> Result<()> {
        for path in [
            &self.root,
            &self.root.join("locks"),
            &self.root.join("installations"),
            &self.root.join("bin"),
        ] {
            host::secure_dir(path)?;
        }
        let index = self.root.join("registry.json");
        if !index.exists() {
            write_json(
                &index,
                &serde_json::json!({"schema_version":1,"instances":[]}),
            )?;
        }
        Ok(())
    }
    pub fn instance(&self, id: Uuid) -> PathBuf {
        self.root.join("installations").join(id.to_string())
    }
    pub fn read(&self, id: Uuid) -> Result<Installation> {
        let i: Installation = read_json(&self.instance(id).join("installation.json"))?;
        ensure!(
            i.schema_version == 1
                && i.plan.id == id
                && i.plan.project == format!("factorix-{}", id.simple()),
            "Unrecognized installation identity; no action taken"
        );
        Ok(i)
    }
    pub fn list(&self) -> Result<Vec<Installation>> {
        let (known, unavailable) = self.inventory()?;
        ensure!(unavailable.is_empty(), "Incomplete installation metadata. Review the affected UUIDs in Manager.");
        Ok(known)
    }
    /// Discovery remains usable even when another installation is incomplete.
    /// Never expose raw parse errors or follow links into an unrecognized directory.
    pub fn inventory(&self) -> Result<(Vec<Installation>, Vec<Uuid>)> {
        let p = self.root.join("installations");
        if !p.exists() {
            return Ok((vec![], vec![]));
        }
        no_links(&p)?;
        let mut found = vec![];
        let mut unavailable = vec![];
        for item in fs::read_dir(p)? {
            let item = item?;
            if let Some(id) = item
                .file_name()
                .to_str()
                .and_then(|s| Uuid::parse_str(s).ok())
            {
                if item.path() != self.instance(id) {
                    unavailable.push(id);
                    continue;
                }
                match self.read(id) {
                    Ok(i) => found.push(i),
                    Err(_) => unavailable.push(id),
                }
            }
        }
        found.sort_by_key(|i| i.plan.id);
        unavailable.sort_unstable();
        Ok((found, unavailable))
    }
    pub fn install_manager(&self) -> Result<PathBuf> {
        let path = self.root.join("bin").join(if cfg!(windows) {
            "factorixctl.exe"
        } else {
            "factorixctl"
        });
        let current = std::env::current_exe()?;
        no_links(&current)?;
        let provenance = self.root.join("bin/manager.json");
        if path.exists() {
            no_links(&path)?;
            let info: serde_json::Value = read_json(&provenance)?;
            ensure!(
                info["sha256"] == crate::verification::hash(&path)?,
                "Existing Manager is not recognized. No overwrite was attempted"
            );
            return Ok(path);
        }
        ensure!(
            fs::metadata(&current)?.len() <= 64 * 1024 * 1024,
            "Manager executable is unexpectedly large"
        );
        let hash = crate::verification::hash(&current)?;
        write_json(
            &provenance,
            &serde_json::json!({"schema_version":1,"sha256":hash}),
        )?;
        write(&path, &fs::read(current)?)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&path, fs::Permissions::from_mode(0o700))?;
        }
        ensure!(
            crate::verification::hash(&path)? == hash,
            "Manager executable failed integrity verification"
        );
        Ok(path)
    }
    pub fn update_index(&self) -> Result<()> {
        let ids: Vec<_> = self.list()?.into_iter().map(|i| i.plan.id).collect();
        write_json(
            &self.root.join("registry.json"),
            &serde_json::json!({"schema_version":1,"instances":ids}),
        )
    }
    pub fn lock(&self, key: &str) -> Result<File> {
        ensure!(
            !key.is_empty() && key.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-'),
            "Invalid lock key"
        );
        let p = self.root.join("locks").join(format!("{key}.lock"));
        no_links(p.parent().context("Invalid lock location")?)?;
        if p.exists() {
            no_links(&p)?;
        }
        let f = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(p)?;
        FileExt::try_lock_exclusive(&f).context("Another FactoriX operation is active")?;
        Ok(f)
    }
}

pub fn no_links(p: &Path) -> Result<()> {
    for ancestor in p.ancestors().filter(|a| !a.as_os_str().is_empty()) {
        let metadata = fs::symlink_metadata(ancestor)?;
        ensure!(
            !metadata.file_type().is_symlink(),
            "Managed file path contains a symbolic link"
        );
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            ensure!(
                metadata.file_attributes() & 0x400 == 0,
                "Managed file path contains a reparse point"
            );
        }
    }
    Ok(())
}
pub fn read_json<T: DeserializeOwned>(p: &Path) -> Result<T> {
    no_links(p)?;
    ensure!(
        fs::metadata(p)?.len() <= 16 * 1024 * 1024,
        "Managed metadata exceeds size limit"
    );
    Ok(serde_json::from_slice(&fs::read(p)?)?)
}
pub fn write_json(p: &Path, v: &impl Serialize) -> Result<()> {
    write(p, &serde_json::to_vec_pretty(v)?)
}
pub fn write(p: &Path, v: &[u8]) -> Result<()> {
    let parent = p.parent().context("Missing managed file directory")?;
    no_links(parent)?;
    if p.exists() {
        no_links(p)?;
    }
    let temp = parent.join(format!(".factorix-{}.tmp", Uuid::new_v4()));
    let result = (|| -> Result<()> {
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut f = options.open(&temp)?;
        f.write_all(v)?;
        f.sync_all()?;
        drop(f);
        fs::rename(&temp, p)?;
        #[cfg(unix)]
        File::open(parent)?.sync_all()?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temp);
    }
    result
}
