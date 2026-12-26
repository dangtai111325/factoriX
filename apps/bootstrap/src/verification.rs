//! Offline bundle integrity, Docker image archive validation, and runtime verification.
//!
//! Nothing in this module mutates the host while verifying. The extracted offline media is
//! checked byte for byte against `release/SHA256SUMS.txt`, every path is proved to stay inside
//! the package, and the image archive is inspected entry by entry so that only the exact tags
//! and config IDs named by `release/manifest.json` can reach `docker load`. Runtime verification
//! is read-only: it inspects the project's own containers, runs authenticated probes through
//! those containers with credentials supplied on stdin, and pins the public TLS certificate that
//! the app container generated for itself. Private keys are never read.

use anyhow::{anyhow, bail, ensure, Context, Result};
use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine as _;
use flate2::read::GzDecoder;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::time::Duration;
use tar::{Archive, EntryType};

use crate::docker::Docker;

/// Package-relative release manifest. Public fields are part of the packaging contract.
pub const MANIFEST_PATH: &str = "release/manifest.json";
/// Package-relative checksum list. The package fingerprint is the SHA-256 of this file.
pub const CHECKSUMS_PATH: &str = "release/SHA256SUMS.txt";
/// Package-relative single image archive (gzip-compressed docker archive).
pub const ARCHIVE_PATH: &str = "images/factorix-images.tar.gz";
/// Compose project directory inside the package.
pub const DEPLOYMENT_DIR: &str = "deployment";
/// Compose file name inside [`DEPLOYMENT_DIR`].
pub const COMPOSE_FILE: &str = "compose.yaml";
/// Generated environment file name next to the compose file.
pub const ENV_FILE: &str = "installation.env";
/// Compose services, in dependency order.
pub const SERVICES: &[&str] = &["postgres", "rabbitmq", "tdengine", "app"];
/// Image keys a release manifest must contain, and only these.
pub const REQUIRED_IMAGES: &[&str] = &["app", "postgres", "rabbitmq", "tdengine"];
/// Permanent record of release versions whose data-service labels are still accepted.
pub const RELEASE_VERSIONS_FILE: &str = "release-versions.json";
/// Optional update-agent secret file mounted into new app containers.
pub const UPDATE_SECRET_FILE: &str = "update-secret";
/// Container destination for the update-agent secret.
pub const UPDATE_SECRET_DESTINATION: &str = "/run/secrets/update-secret";
const MAX_RELEASE_VERSIONS: usize = 128;

const MANIFEST_LIMIT: u64 = 1024 * 1024;
const CHECKSUMS_LIMIT: u64 = 8 * 1024 * 1024;
const ENV_LIMIT: u64 = 128 * 1024;
const ARCHIVE_LIMIT: u64 = 64 * 1024 * 1024 * 1024;
const ENTRY_METADATA_LIMIT: u64 = 4 * 1024 * 1024;
const OCI_BLOB_LIMIT: u64 = 512 * 1024;
const OCI_BLOB_TOTAL: u64 = 64 * 1024 * 1024;
const UNCOMPRESSED_LIMIT: u64 = 128 * 1024 * 1024 * 1024;
const MAX_ENTRIES: usize = 400_000;
const HTTP_LIMIT: u64 = 512 * 1024;
const HASH_BUFFER: usize = 1024 * 1024;

/// Release manifest (`release/manifest.json`).
///
/// The format is versioned by `schema_version` and parsed strictly: unknown keys are rejected so a
/// newer packager cannot silently ship metadata this installer does not understand.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    pub schema_version: u32,
    pub version: String,
    pub source_commit: String,
    pub alembic_head: String,
    pub images: BTreeMap<String, Image>,
    /// Capabilities the release declares. Only the approved, implemented set may be present, and
    /// none of them may be requested until this installer implements them.
    #[serde(default)]
    pub capabilities: Capabilities,
}

/// Approved release capabilities. The object is optional so older manifests remain readable, and
/// unknown capability names are rejected rather than silently ignored.
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Capabilities {
    /// Online packages with a pinned update root enable the per-installation Agent.
    #[serde(default)]
    pub ota: bool,
    /// Reserved: this installer does not manage database encryption at rest.
    #[serde(default)]
    pub managed_database_encryption: bool,
}

/// One image of the release.
///
/// `image_id` is the immutable image config digest stored in the archive. `manifest_digest` is the
/// OCI image manifest digest, recorded by the packager when the archive carries an OCI
/// representation; the engine may report either digest after a load depending on its image store.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Image {
    pub alias: String,
    pub image_id: String,
    #[serde(default)]
    pub manifest_digest: Option<String>,
}

impl Image {
    /// Whether an engine-reported image ID is one this release verified in the archive.
    ///
    /// Accepts exactly the config digest, or the OCI manifest digest when the packager recorded
    /// one and the archive was verified against it. Anything else is another image.
    pub fn matches_engine_id(&self, engine_id: &str) -> bool {
        let engine_id = engine_id.trim();
        engine_id == self.image_id || self.manifest_digest.as_deref() == Some(engine_id)
    }
}

impl Manifest {
    pub fn is_online(&self) -> bool {
        self.schema_version == 2
    }

    fn archive_images(&self) -> Result<BTreeMap<String, Image>> {
        if self.is_online() {
            let app = self
                .images
                .get("app")
                .ok_or_else(|| anyhow!("Online release manifest has no application image"))?;
            return Ok(BTreeMap::from([("app".to_string(), app.clone())]));
        }
        Ok(self.images.clone())
    }

    fn image_by_alias(&self, alias: &str) -> Result<&Image> {
        self.images.values().find(|image| image.alias == alias)
            .ok_or_else(|| anyhow!("Release manifest has no image for tag {alias}"))
    }

    /// Reject metadata this installer cannot honestly act on.
    pub fn validate(&self) -> Result<()> {
        ensure!(matches!(self.schema_version, 1 | 2), "Unsupported release manifest schema version");
        ensure!(
            !self.version.is_empty()
                && self.version.len() <= 64
                && self.version.bytes().all(|b| b.is_ascii_alphanumeric() || b".+-".contains(&b)),
            "Release manifest has an invalid version string"
        );
        ensure!(
            (7..=64).contains(&self.source_commit.len())
                && self.source_commit.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()),
            "Release manifest has an invalid source commit"
        );
        ensure!(
            !self.alembic_head.is_empty()
                && self.alembic_head.len() <= 120
                && self.alembic_head.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'),
            "Release manifest has an invalid Alembic head"
        );
        ensure!(
            self.images.len() == REQUIRED_IMAGES.len()
                && REQUIRED_IMAGES.iter().all(|key| self.images.contains_key(*key)),
            "Release manifest must describe exactly app, postgres, rabbitmq and tdengine"
        );
        let mut aliases = BTreeSet::new();
        let mut ids = BTreeSet::new();
        let mut manifests = BTreeSet::new();
        for image in self.images.values() {
            validate_alias(&image.alias)?;
            validate_image_id(&image.image_id)?;
            ensure!(aliases.insert(image.alias.clone()), "Release manifest repeats an image tag");
            ensure!(ids.insert(image.image_id.clone()), "Release manifest repeats an image ID");
            if let Some(digest) = image.manifest_digest.as_deref() {
                validate_image_id(digest)?;
                ensure!(
                    manifests.insert(digest.to_string()),
                    "Release manifest repeats an OCI manifest digest"
                );
            }
            if self.is_online() {
                ensure!(
                    image.manifest_digest.is_some(),
                    "Online release manifest requires manifest and config digests for every image"
                );
            }
        }
        ensure!(
            !self.capabilities.ota
                || (self.is_online()
                    && crate::release_channel::trust_anchor_status()
                        .ok()
                        .and_then(|status| status["configured"].as_bool())
                        .unwrap_or(false)),
            "Release requires over-the-air updates, which this installer does not provide"
        );
        ensure!(
            !self.capabilities.managed_database_encryption,
            "Release requires managed database encryption, which this installer does not provide"
        );
        Ok(())
    }
}

/// Verified offline package. Opened only after every shipped file proved its checksum.
#[derive(Debug)]
pub struct Package {
    pub root: PathBuf,
    pub manifest: Manifest,
    pub archive: PathBuf,
    files: BTreeMap<String, String>,
}

/// Archive layout that was accepted, for reporting.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ArchiveFormat {
    DockerLegacy,
    OciLayout,
    /// Docker 25+ writes a legacy `manifest.json` next to an OCI layout; both were cross-checked.
    DockerHybrid,
    NestedDockerTar,
}

impl ArchiveFormat {
    pub fn as_str(self) -> &'static str {
        match self {
            ArchiveFormat::DockerLegacy => "docker-legacy",
            ArchiveFormat::OciLayout => "oci-layout",
            ArchiveFormat::DockerHybrid => "docker-hybrid",
            ArchiveFormat::NestedDockerTar => "nested-docker-tar",
        }
    }
}

/// One image as advertised by the archive.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ArchiveImage {
    /// Config digest (`sha256:<64hex>`), the engine's usual image ID.
    pub image_id: String,
    /// OCI image manifest digest, when the archive has an OCI representation for this tag.
    pub manifest_digest: Option<String>,
}

/// Result of a fresh archive inspection.
#[derive(Clone, Debug)]
pub struct ArchiveReport {
    pub format: ArchiveFormat,
    /// tag -> verified digests, exactly what the archive advertises.
    pub images: BTreeMap<String, ArchiveImage>,
    pub bytes: u64,
}

impl Package {
    /// Verify and open an extracted offline package rooted at `root`.
    ///
    /// The checksum set must describe every regular file in the package; any unlisted file, any
    /// symbolic link, and any file whose digest differs is a hard failure. `release/SHA256SUMS.txt`
    /// is the only file that cannot list itself.
    pub fn open(root: &Path) -> Result<Package> {
        let root = canonical_package_root(root)?;
        ensure!(
            root.join(DEPLOYMENT_DIR).join(COMPOSE_FILE).is_file(),
            "Package is missing {DEPLOYMENT_DIR}/{COMPOSE_FILE}"
        );
        let manifest = read_manifest(&root)?;
        manifest.validate()?;
        let files = read_checksums(&root)?;
        for required in [MANIFEST_PATH, CHECKSUMS_PATH, ARCHIVE_PATH, "deployment/compose.yaml"] {
            if required != CHECKSUMS_PATH {
                ensure!(
                    files.contains_key(required),
                    "Package checksums do not list {required}"
                );
            }
        }
        verify_tree(&root, &files)?;
        let archive = root.join(ARCHIVE_PATH);
        let expected = manifest.archive_images()?;
        let report = verify_archive(&archive, &expected)?;
        ensure!(
            report.bytes == fs::metadata(&archive)?.len() && report.images.len() == expected.len(),
            "The {} archive size or release image set changed during verification",
            report.format.as_str()
        );
        Ok(Package {
            root,
            manifest,
            archive,
            files,
        })
    }

    /// SHA-256 of `release/SHA256SUMS.txt`, the package fingerprint.
    pub fn fingerprint(&self) -> Result<String> {
        hash(&self.root.join(CHECKSUMS_PATH))
    }

    /// Bind the exact launcher bytes to the same checksum buffer whose fingerprint
    /// the signed channel authorizes, even if the extraction directory changes.
    pub fn launcher_bytes(&self) -> Result<(Vec<u8>, String)> {
        let name = if cfg!(windows) { "Setup-Windows.exe" } else { "bin/factorixctl-linux-amd64" };
        let path = self.root.join(name);
        ensure!(path.canonicalize()? == std::env::current_exe()?.canonicalize()?, "Run the launcher inside the extracted installer");
        ensure!(fs::symlink_metadata(&path)?.len() <= 64 * 1024 * 1024, "Oversized launcher");
        let bytes = fs::read(path)?;
        let checksums = checksum_bytes(&self.root)?;
        let entries = parse_checksums(&checksums)?;
        let hash = format!("{:x}", Sha256::digest(&bytes));
        ensure!(entries == self.files && entries.get(name) == Some(&hash), "Launcher checksum mismatch");
        Ok((bytes, format!("{:x}", Sha256::digest(&checksums))))
    }

    /// Re-hash the image archive and re-inspect its tags/config IDs.
    ///
    /// Call this immediately before [`Package::load`] (which also calls it) so a package modified
    /// after [`Package::open`] cannot reach the daemon.
    pub fn inspect_archive(&self) -> Result<ArchiveReport> {
        let expected = self
            .files
            .get(ARCHIVE_PATH)
            .ok_or_else(|| anyhow!("Package checksums do not list {ARCHIVE_PATH}"))?;
        let actual = hash(&self.archive)?;
        ensure!(&actual == expected, "Image archive changed after package verification");
        verify_archive(&self.archive, &self.manifest.archive_images()?)
    }

    /// Load exactly the release images into the local daemon, after a fresh archive inspection.
    ///
    /// Refuses to replace an existing tag that points at a different image, so a stray local build
    /// cannot be silently overwritten (and a manifest/tag collision is surfaced instead).
    pub fn load(&self, docker: &Docker) -> Result<()> {
        docker.check_identity()?;
        let mut report = self.inspect_archive()?;
        if self.manifest.is_online() {
            for image in self.manifest.images.values() {
                Self::online_alias_is_ready(docker, image)?;
            }
            self.prepare_online_dependencies(docker)?;
            report = self.inspect_archive()?;
            docker.check_identity()?;
            for (service, image) in &self.manifest.images {
                let ready = Self::online_alias_is_ready(docker, image)?;
                ensure!(
                    service == "app" || ready,
                    "Pinned dependency alias {} is unavailable before archive load",
                    image.alias
                );
            }
        } else {
            for alias in report.images.keys() {
                let image = self.manifest.image_by_alias(alias)?;
                if let Some(existing) = docker.image_id(alias)? {
                    ensure!(
                        image.matches_engine_id(&existing),
                        "Refusing to replace existing tag {alias} that points at a different image"
                    );
                }
            }
        }
        let argv: Vec<OsString> = vec![
            "load".into(),
            "--input".into(),
            self.archive.clone().into_os_string(),
        ];
        docker
            .run_os(&argv, None, 1800)
            .context("Could not load the release archive")?;
        for alias in report.images.keys() {
            let image = self.manifest.image_by_alias(alias)?;
            if self.manifest.is_online() {
                let loaded = Self::inspect_online_reference(docker, alias, image)?;
                ensure!(
                    loaded.is_some(),
                    "Loaded image {alias} does not match the release manifest"
                );
            } else {
                let loaded = docker.image_id(alias)?;
                let matches = loaded
                    .as_deref()
                    .map(|engine_id| image.matches_engine_id(engine_id))
                    .unwrap_or(false);
                ensure!(
                    matches,
                    "Loaded image {alias} does not match the release manifest"
                );
            }
        }
        Ok(())
    }

    fn inspect_online_reference(docker: &Docker, reference: &str, expected: &Image) -> Result<Option<String>> {
        let Some(inspected) = docker.inspect_image(reference)? else {
            return Ok(None);
        };
        ensure!(
            inspected["Os"] == "linux" && inspected["Architecture"] == "amd64",
            "Image {reference} is not linux/amd64"
        );
        let id = inspected["Id"]
            .as_str()
            .filter(|id| !id.is_empty())
            .ok_or_else(|| anyhow!("Docker reported no identity for {reference}"))?;
        ensure!(
            expected.matches_engine_id(id),
            "Image {reference} does not match the pinned release identity"
        );
        Ok(Some(id.to_string()))
    }

    fn online_alias_is_ready(docker: &Docker, image: &Image) -> Result<bool> {
        let Some(existing) = docker.image_id(&image.alias)? else {
            return Ok(false);
        };
        ensure!(
            image.matches_engine_id(&existing),
            "Refusing to replace existing tag {} that points at a different image",
            image.alias
        );
        let inspected = Self::inspect_online_reference(docker, &image.alias, image)?;
        ensure!(
            inspected.is_some(),
            "Existing tag {} is not an inspectable linux/amd64 release image",
            image.alias
        );
        Ok(true)
    }

    fn tag_online_alias(docker: &Docker, image: &Image, source_ref: &str) -> Result<()> {
        docker.check_identity()?;
        if Self::online_alias_is_ready(docker, image)? {
            return Ok(());
        }
        docker.run(&["image", "tag", source_ref, &image.alias], None, 30)?;
        ensure!(
            Self::online_alias_is_ready(docker, image)?,
            "Tagged image {} does not match the release manifest",
            image.alias
        );
        Ok(())
    }

    fn prepare_online_dependencies(&self, docker: &Docker) -> Result<()> {
        for (service, repository) in [
            ("tdengine", "docker.io/tdengine/tsdb"),
            ("postgres", "docker.io/library/postgres"),
            ("rabbitmq", "docker.io/library/rabbitmq"),
        ] {
            let expected = self
                .manifest
                .images
                .get(service)
                .ok_or_else(|| anyhow!("Online release manifest has no {service} identity"))?;
            if Self::online_alias_is_ready(docker, expected)? {
                continue;
            }
            let digest = expected
                .manifest_digest
                .as_deref()
                .ok_or_else(|| anyhow!("Online dependency {service} has no pinned manifest digest"))?;
            let reference = format!("{repository}@{digest}");
            let mut id = Self::inspect_online_reference(docker, &reference, expected)?;
            if id.is_none() {
                // A failed pull can still have finished in Docker. Re-inspect before one retry.
                // Never retry a digest/platform/alias mismatch or a changed daemon.
                for attempt in 0..2 {
                    docker.check_identity()?;
                    let result = docker.run(&["image", "pull", "--platform", "linux/amd64", &reference], None, 1800);
                    docker.check_identity()?;
                    id = Self::inspect_online_reference(docker, &reference, expected)?;
                    if id.is_some() { break; }
                    if attempt == 1 || result.is_ok() {
                        result.with_context(|| format!("Could not download pinned official image for {service}; retry Setup after checking access"))?;
                        break;
                    }
                    if !cfg!(test) { std::thread::sleep(std::time::Duration::from_secs(2)); }
                }
                ensure!(id.is_some(), "Pinned dependency image for {service} is unavailable after pull");
            }
            ensure!(id.is_some(), "Pinned dependency image for {service} is unavailable");
            Self::tag_online_alias(docker, expected, &reference)?;
        }
        Ok(())
    }

    /// Return a verified already-local PostgreSQL reference for the explicit preflight probe.
    /// Never pulls, tags, or checks TDengine. `None` means the probe must be skipped.
    pub fn local_online_probe_postgres(&self, docker: &Docker) -> Result<Option<String>> {
        ensure!(self.manifest.is_online(), "Only online packages use local dependency probing");
        let expected = self
            .manifest
            .images
            .get("postgres")
            .ok_or_else(|| anyhow!("Online release manifest has no postgres identity"))?;
        if Self::online_alias_is_ready(docker, expected)? {
            return Ok(Some(expected.alias.clone()));
        }
        let digest = expected
            .manifest_digest
            .as_deref()
            .ok_or_else(|| anyhow!("Online postgres has no pinned manifest digest"))?;
        let reference = format!("docker.io/library/postgres@{digest}");
        if Self::inspect_online_reference(docker, &reference, expected)?.is_some() {
            return Ok(Some(reference));
        }
        Ok(None)
    }

}

/// Streaming lowercase SHA-256 of a regular file.
pub fn hash(path: &Path) -> Result<String> {
    let meta = fs::symlink_metadata(path)
        .with_context(|| format!("Could not read {}", path.display()))?;
    ensure!(
        meta.file_type().is_file(),
        "{} is not a regular file",
        path.display()
    );
    let mut file = File::open(path).with_context(|| format!("Could not open {}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; HASH_BUFFER];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hex::encode(hasher.finalize()))
}

fn canonical_package_root(root: &Path) -> Result<PathBuf> {
    let meta = fs::metadata(root).with_context(|| format!("Package folder {} is unavailable", root.display()))?;
    ensure!(meta.is_dir(), "Package root must be a directory");
    root.canonicalize()
        .with_context(|| format!("Could not resolve {}", root.display()))
}

fn read_manifest(root: &Path) -> Result<Manifest> {
    let path = root.join(MANIFEST_PATH);
    let meta = fs::symlink_metadata(&path)
        .with_context(|| format!("Package is missing {MANIFEST_PATH}"))?;
    ensure!(meta.file_type().is_file(), "{MANIFEST_PATH} is not a regular file");
    ensure!(meta.len() > 0 && meta.len() <= MANIFEST_LIMIT, "{MANIFEST_PATH} has an unexpected size");
    let bytes = fs::read(&path).with_context(|| format!("Could not read {MANIFEST_PATH}"))?;
    serde_json::from_slice(&bytes).context("Release manifest is not valid JSON for this installer")
}

fn read_checksums(root: &Path) -> Result<BTreeMap<String, String>> {
    parse_checksums(&checksum_bytes(root)?)
}

fn checksum_bytes(root: &Path) -> Result<Vec<u8>> {
    let path = root.join(CHECKSUMS_PATH);
    let meta = fs::symlink_metadata(&path)
        .with_context(|| format!("Package is missing {CHECKSUMS_PATH}"))?;
    ensure!(meta.file_type().is_file(), "{CHECKSUMS_PATH} is not a regular file");
    ensure!(meta.len() > 0 && meta.len() <= CHECKSUMS_LIMIT, "{CHECKSUMS_PATH} has an unexpected size");
    let mut bytes = Vec::new();
    File::open(path)?.take(CHECKSUMS_LIMIT + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 == meta.len(), "Package checksum file changed");
    Ok(bytes)
}

fn parse_checksums(file: &[u8]) -> Result<BTreeMap<String, String>> {
    let mut sums = BTreeMap::new();
    for (index, line) in BufReader::new(file).lines().enumerate() {
        let line = line?;
        let line = line.trim_end_matches('\r');
        if line.is_empty() {
            continue;
        }
        let number = index + 1;
        ensure!(line.len() > 66 && line.is_char_boundary(64), "Malformed {CHECKSUMS_PATH} line {number}");
        let (digest, rest) = line.split_at(64);
        ensure!(
            digest.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()),
            "Malformed {CHECKSUMS_PATH} digest on line {number}"
        );
        ensure!(
            rest.starts_with("  ") || rest.starts_with(" *"),
            "Malformed {CHECKSUMS_PATH} separator on line {number}"
        );
        let relative = relative_path(&rest[2..])?;
        ensure!(
            relative != CHECKSUMS_PATH,
            "{CHECKSUMS_PATH} must not list itself"
        );
        ensure!(
            sums.insert(relative.clone(), digest.to_string()).is_none(),
            "{CHECKSUMS_PATH} lists {relative} twice"
        );
    }
    ensure!(!sums.is_empty(), "{CHECKSUMS_PATH} is empty");
    Ok(sums)
}

fn verify_tree(root: &Path, sums: &BTreeMap<String, String>) -> Result<()> {
    let mut seen = BTreeSet::new();
    walk_tree(root, "", sums, &mut seen)?;
    if seen.len() != sums.len() {
        let missing: Vec<&str> = sums
            .keys()
            .filter(|name| !seen.contains(*name))
            .map(|name| name.as_str())
            .take(8)
            .collect();
        bail!(
            "Package is missing {} file(s) listed in {CHECKSUMS_PATH}: {}",
            sums.len() - seen.len(),
            missing.join(", ")
        );
    }
    Ok(())
}

fn walk_tree(
    directory: &Path,
    prefix: &str,
    sums: &BTreeMap<String, String>,
    seen: &mut BTreeSet<String>,
) -> Result<()> {
    for item in fs::read_dir(directory)
        .with_context(|| format!("Could not list {}", directory.display()))?
    {
        let item = item?;
        let name = item
            .file_name()
            .to_str()
            .ok_or_else(|| anyhow!("Package contains a path that is not valid UTF-8"))?
            .to_string();
        ensure!(
            name != "." && name != ".." && !name.contains('/') && !name.contains('\\'),
            "Package contains an invalid file name"
        );
        let relative = if prefix.is_empty() {
            name
        } else {
            format!("{prefix}/{name}")
        };
        let meta = fs::symlink_metadata(item.path())?;
        ensure!(
            !meta.file_type().is_symlink(),
            "Package contains a symbolic link at {relative}"
        );
        if relative == CHECKSUMS_PATH {
            continue;
        }
        if meta.is_dir() {
            walk_tree(&item.path(), &relative, sums, seen)?;
            continue;
        }
        ensure!(
            meta.is_file(),
            "Package contains an unsupported file type at {relative}"
        );
        let expected = sums.get(&relative).ok_or_else(|| {
            anyhow!("Package file {relative} is not listed in {CHECKSUMS_PATH}")
        })?;
        ensure!(seen.insert(relative.clone()), "Package contains {relative} twice");
        let actual = hash(&item.path())?;
        ensure!(&actual == expected, "Checksum mismatch for {relative}");
    }
    Ok(())
}

fn validate_alias(alias: &str) -> Result<()> {
    ensure!(
        !alias.is_empty() && alias.len() <= 255,
        "Release manifest has an invalid image tag"
    );
    ensure!(
        !alias.contains('@') && !alias.chars().any(|c| c.is_whitespace() || c.is_control()),
        "Release manifest has an invalid image tag"
    );
    let (repository, tag) = alias
        .rsplit_once(':')
        .ok_or_else(|| anyhow!("Release manifest image tag must include a tag"))?;
    ensure!(
        !repository.is_empty()
            && repository.len() <= 200
            && repository.bytes().all(|b| {
                b.is_ascii_lowercase() || b.is_ascii_digit() || b"._/-".contains(&b)
            })
            && !repository.starts_with('/')
            && !repository.ends_with('/')
            && !repository.contains("//"),
        "Release manifest has an invalid image repository"
    );
    ensure!(
        !tag.is_empty()
            && tag.len() <= 128
            && tag
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
            && !tag.starts_with('-'),
        "Release manifest has an invalid image tag"
    );
    Ok(())
}

fn validate_image_id(id: &str) -> Result<()> {
    let digest = id
        .strip_prefix("sha256:")
        .ok_or_else(|| anyhow!("Release manifest image ID must be a sha256 digest"))?;
    ensure!(
        digest.len() == 64
            && digest
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()),
        "Release manifest image ID must be a sha256 digest"
    );
    Ok(())
}

/// Normalize a package/archive relative path and prove it is contained.
fn relative_path(raw: &str) -> Result<String> {
    let mut value = raw.trim_end_matches('/');
    while let Some(rest) = value.strip_prefix("./") {
        value = rest;
    }
    ensure!(!value.is_empty(), "Archive or checksum contains an empty path");
    ensure!(value.len() <= 512, "Archive or checksum contains an over-long path");
    ensure!(
        !value.starts_with('/') && !value.contains('\\') && !value.contains('\0') && !value.contains(':'),
        "Archive or checksum contains a non-contained path"
    );
    for component in value.split('/') {
        ensure!(
            !component.is_empty() && component != "." && component != "..",
            "Archive or checksum contains a non-contained path"
        );
    }
    Ok(value.to_string())
}

/// Inspect a docker archive and return the tags/digests it would load.
///
/// The archive must advertise exactly the release tags and, per tag, the exact config digest. If a
/// release image declares an OCI manifest digest, the archive must carry an OCI representation for
/// that tag whose manifest digest matches. When both the legacy `manifest.json` and the OCI layout
/// are present (Docker 25+), both are parsed and cross-checked instead of trusting either alone.
/// Conversely, an archive that carries an OCI representation for a tag requires the release
/// manifest to declare that manifest digest: an engine with the containerd image store reports the
/// manifest digest as the image ID after load.
pub fn verify_archive(path: &Path, expected: &BTreeMap<String, Image>) -> Result<ArchiveReport> {
    let meta = fs::symlink_metadata(path)
        .with_context(|| format!("Image archive {} is unavailable", path.display()))?;
    ensure!(
        meta.file_type().is_file(),
        "Image archive {} is not a regular file",
        path.display()
    );
    ensure!(
        meta.len() > 0 && meta.len() <= ARCHIVE_LIMIT,
        "Image archive has an unexpected size"
    );
    let file = File::open(path)?;
    let layout = inspect_stream(Box::new(BufReader::new(file)), 0)?;
    ensure!(
        layout.images.len() == expected.len(),
        "Docker archive does not contain exactly the release image set"
    );
    for image in expected.values() {
        let observed = layout.images.get(&image.alias).ok_or_else(|| {
            anyhow!("Docker archive is missing the release tag {}", image.alias)
        })?;
        ensure!(
            observed.image_id == image.image_id,
            "Docker archive config digest does not match the release manifest"
        );
        match (
            image.manifest_digest.as_deref(),
            observed.manifest_digest.as_deref(),
        ) {
            (Some(wanted), Some(found)) => ensure!(
                wanted == found,
                "Docker archive OCI manifest digest does not match the release manifest"
            ),
            (Some(_), None) => bail!(
                "Docker archive has no OCI manifest for a release image that declares one"
            ),
            (None, Some(_)) => bail!(
                "Release manifest does not declare the OCI manifest digest this archive will load"
            ),
            (None, None) => {}
        }
    }
    let images = layout
        .images
        .into_iter()
        .map(|(alias, observed)| {
            (
                alias,
                ArchiveImage {
                    image_id: observed.image_id,
                    manifest_digest: observed.manifest_digest,
                },
            )
        })
        .collect();
    Ok(ArchiveReport {
        format: layout.format,
        images,
        bytes: meta.len(),
    })
}

struct Layout {
    format: ArchiveFormat,
    images: BTreeMap<String, ObservedImage>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct ObservedImage {
    image_id: String,
    manifest_digest: Option<String>,
    platform: Option<OciPlatform>,
}

#[derive(Default)]
struct Scan {
    files: BTreeMap<String, u64>,
    legacy: Option<Vec<u8>>,
    index: Option<Vec<u8>>,
    oci_layout: Option<Vec<u8>>,
    blobs: BTreeMap<String, Vec<u8>>,
    blob_bytes: u64,
}

fn inspect_stream<'a>(reader: Box<dyn Read + 'a>, depth: u8) -> Result<Layout> {
    let mut reader = BufReader::new(reader);
    let compressed = {
        let head = reader.fill_buf()?;
        head.len() >= 2 && head[0] == 0x1f && head[1] == 0x8b
    };
    if compressed {
        inspect_tar(GzDecoder::new(reader), depth)
    } else {
        inspect_tar(reader, depth)
    }
}

fn inspect_tar<R: Read>(reader: R, depth: u8) -> Result<Layout> {
    let mut archive = Archive::new(reader);
    let mut scan = Scan::default();
    let mut total = 0u64;
    let mut count = 0usize;
    let mut top_files = 0usize;
    let mut nested: Option<Layout> = None;

    for item in archive.entries().context("Could not read the Docker archive")? {
        let mut entry = item.context("Could not read a Docker archive entry")?;
        count += 1;
        ensure!(count <= MAX_ENTRIES, "Docker archive has too many entries");
        let raw = entry.path_bytes();
        let raw = std::str::from_utf8(&raw)
            .context("Docker archive contains a path that is not valid UTF-8")?;
        let name = relative_path(raw)?;
        let size = entry.size();
        total = total.saturating_add(size);
        ensure!(total <= UNCOMPRESSED_LIMIT, "Docker archive expands beyond the supported size");

        match entry.header().entry_type() {
            EntryType::Directory => continue,
            EntryType::Regular => {}
            EntryType::Symlink | EntryType::Link => {
                bail!("Docker archive contains a link at {name}")
            }
            _ => bail!("Docker archive contains an unsupported entry at {name}"),
        }

        ensure!(
            scan.files.insert(name.clone(), size).is_none(),
            "Docker archive repeats the entry {name}"
        );
        let top_level = !name.contains('/');
        if top_level {
            top_files += 1;
        }

        if top_level && name == "manifest.json" {
            ensure!(scan.legacy.is_none(), "Docker archive repeats manifest.json");
            scan.legacy = Some(read_entry(&mut entry, ENTRY_METADATA_LIMIT)?);
        } else if top_level && name == "index.json" {
            ensure!(scan.index.is_none(), "Docker archive repeats index.json");
            scan.index = Some(read_entry(&mut entry, ENTRY_METADATA_LIMIT)?);
        } else if top_level && name == "oci-layout" {
            scan.oci_layout = Some(read_entry(&mut entry, ENTRY_METADATA_LIMIT)?);
        } else if name.starts_with("blobs/sha256/") && size <= OCI_BLOB_LIMIT {
            if scan.blob_bytes.saturating_add(size) <= OCI_BLOB_TOTAL {
                let data = read_entry(&mut entry, OCI_BLOB_LIMIT)?;
                scan.blob_bytes += size;
                scan.blobs.insert(name.clone(), data);
            }
        }

        if top_level
            && name.ends_with(".tar")
            && scan.legacy.is_none()
            && scan.index.is_none()
            && top_files == 1
        {
            ensure!(depth < 1, "Docker archive is nested more than one level");
            let inner = BufReader::new(&mut entry);
            nested = Some(inspect_stream(Box::new(inner), depth + 1)?);
        }
    }

    if let Some(inner) = nested {
        ensure!(
            scan.legacy.is_none() && scan.index.is_none(),
            "Nested Docker archive has unexpected extra entries"
        );
        ensure!(
            scan.files.len() == 1,
            "Nested Docker archive has unexpected extra entries"
        );
        return Ok(Layout {
            format: ArchiveFormat::NestedDockerTar,
            images: inner.images,
        });
    }
    match (
        scan.legacy.as_deref(),
        scan.index.as_deref(),
        scan.oci_layout.as_deref(),
    ) {
        (Some(legacy), Some(index), Some(layout)) => {
            hybrid_images(legacy, index, layout, &scan)
        }
        (Some(legacy), None, None) => legacy_images(legacy, &scan),
        (None, Some(index), Some(layout)) => {
            let oci = oci_scan(index, layout, &scan)?;
            ensure!(
                !oci.by_alias.is_empty(),
                "Docker archive OCI index carries no release tag"
            );
            Ok(Layout {
                format: ArchiveFormat::OciLayout,
                images: oci.by_alias,
            })
        }
        (Some(_), Some(_), None) | (None, Some(_), None) => {
            bail!("Docker archive has index.json without oci-layout")
        }
        (Some(_), None, Some(_)) => {
            bail!("Docker archive has oci-layout without index.json")
        }
        (None, None, _) => {
            bail!("Unrecognised Docker image archive: expected manifest.json or an OCI index.json")
        }
    }
}

fn read_entry<R: Read>(entry: &mut tar::Entry<'_, R>, limit: u64) -> Result<Vec<u8>> {
    let size = entry.size();
    ensure!(
        size <= limit,
        "Docker archive metadata entry is larger than supported"
    );
    let mut data = Vec::with_capacity(size as usize);
    entry.by_ref().take(limit + 1).read_to_end(&mut data)?;
    ensure!(data.len() as u64 == size, "Docker archive entry is truncated");
    Ok(data)
}

#[derive(Deserialize)]
struct LegacyImage {
    #[serde(rename = "Config")]
    config: String,
    #[serde(rename = "RepoTags", default)]
    repo_tags: Option<Vec<String>>,
    #[serde(rename = "Layers", default)]
    layers: Vec<String>,
}

fn legacy_images(raw: &[u8], scan: &Scan) -> Result<Layout> {
    let entries: Vec<LegacyImage> =
        serde_json::from_slice(raw).context("Docker archive manifest.json is not valid JSON")?;
    ensure!(!entries.is_empty(), "Docker archive manifest.json is empty");
    let mut images = BTreeMap::new();
    let mut configs = BTreeSet::new();
    for entry in entries {
        let config_path = relative_path(&entry.config)?;
        ensure!(
            scan.files.contains_key(&config_path),
            "Docker archive references a missing config file"
        );
        let id = config_id(&config_path)?;
        if config_path.starts_with("blobs/sha256/") {
            if let Some(data) = scan.blobs.get(&config_path) {
                verify_blob(&config_path, data)?;
            }
        }
        ensure!(
            configs.insert(id.clone()),
            "Docker archive repeats an image config ID"
        );
        for layer in &entry.layers {
            let layer_path = relative_path(layer)?;
            ensure!(
                scan.files.contains_key(&layer_path),
                "Docker archive references a missing layer"
            );
        }
        let tags = entry
            .repo_tags
            .ok_or_else(|| anyhow!("Docker archive image has no RepoTags"))?;
        ensure!(!tags.is_empty(), "Docker archive image has no RepoTags");
        for tag in tags {
            validate_alias(&tag)?;
            ensure!(
                images
                    .insert(
                        tag,
                        ObservedImage {
                            image_id: id.clone(),
                            manifest_digest: None,
                            platform: None,
                        },
                    )
                    .is_none(),
                "Docker archive repeats a tag"
            );
        }
    }
    for name in scan.files.keys() {
        if name.contains('/') || !name.ends_with(".json") || name.len() != 69 {
            continue;
        }
        let stem = &name[..64];
        if !stem.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()) {
            continue;
        }
        ensure!(
            configs.contains(&format!("sha256:{stem}")),
            "Docker archive contains an unreferenced image config"
        );
    }
    Ok(Layout {
        format: ArchiveFormat::DockerLegacy,
        images,
    })
}

fn config_id(path: &str) -> Result<String> {
    let base = path.rsplit('/').next().unwrap_or(path);
    let stem = base.strip_suffix(".json").unwrap_or(base);
    let stem = stem.strip_prefix("sha256:").unwrap_or(stem);
    if stem.len() == 64 && stem.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()) {
        return Ok(format!("sha256:{stem}"));
    }
    if base == "json" {
        let mut components = path.rsplit('/');
        components.next();
        if let Some(parent) = components.next() {
            let parent = parent.strip_prefix("sha256:").unwrap_or(parent);
            if parent.len() == 64
                && parent.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            {
                return Ok(format!("sha256:{parent}"));
            }
        }
    }
    bail!("Docker archive config path does not carry an image ID")
}

#[derive(Deserialize)]
struct OciIndex {
    #[serde(default)]
    manifests: Vec<OciDescriptor>,
}

#[derive(Clone, Debug, Default, Deserialize, PartialEq, Eq)]
struct OciPlatform {
    #[serde(default)]
    architecture: String,
    #[serde(default)]
    os: String,
}

#[derive(Clone, Deserialize)]
struct OciDescriptor {
    #[serde(default, rename = "mediaType")]
    media_type: String,
    digest: String,
    #[serde(default)]
    annotations: BTreeMap<String, String>,
    #[serde(default)]
    platform: Option<OciPlatform>,
}

#[derive(Deserialize)]
struct OciManifest {
    config: OciDescriptor,
    #[serde(default)]
    layers: Vec<OciDescriptor>,
}

#[derive(Deserialize)]
struct OciLayoutFile {
    #[serde(rename = "imageLayoutVersion")]
    image_layout_version: String,
}

fn is_attestation(annotations: &BTreeMap<String, String>) -> bool {
    annotations.contains_key("io.containerd.manifest.subject")
        || annotations.get("vnd.docker.reference.type").map(String::as_str)
            == Some("attestation-manifest")
        || annotations.contains_key("vnd.docker.reference.digest")
}

fn is_unknown_platform(platform: &Option<OciPlatform>) -> bool {
    platform
        .as_ref()
        .map(|platform| platform.os == "unknown" || platform.architecture == "unknown")
        .unwrap_or(false)
}

fn is_amd64(platform: &Option<OciPlatform>) -> bool {
    platform
        .as_ref()
        .map(|platform| {
            platform.os.is_empty()
                || (platform.os == "linux" && platform.architecture == "amd64")
        })
        .unwrap_or(true)
}

struct OciScan {
    /// tag -> observed digests, only for reference names that are valid Docker tags.
    by_alias: BTreeMap<String, ObservedImage>,
    /// amd64 config digest -> verified amd64 OCI image manifest digest.
    amd64: BTreeMap<String, String>,
}

fn oci_scan(index_raw: &[u8], layout_raw: &[u8], scan: &Scan) -> Result<OciScan> {
    let layout: OciLayoutFile =
        serde_json::from_slice(layout_raw).context("Docker archive oci-layout is not valid JSON")?;
    ensure!(
        layout.image_layout_version == "1.0.0",
        "Docker archive uses an unsupported OCI layout version"
    );
    let index: OciIndex =
        serde_json::from_slice(index_raw).context("Docker archive index.json is not valid JSON")?;
    ensure!(!index.manifests.is_empty(), "Docker archive index.json is empty");

    let mut by_alias = BTreeMap::new();
    let mut amd64: BTreeMap<String, String> = BTreeMap::new();
    for descriptor in &index.manifests {
        if is_attestation(&descriptor.annotations) || is_unknown_platform(&descriptor.platform) {
            continue;
        }
        if descriptor.platform.is_some() && !is_amd64(&descriptor.platform) {
            // Multi-platform archives list every platform in the index but only carry the blobs
            // for the platform that was saved; this installer is linux/amd64 only.
            continue;
        }
        let resolved = resolve_descriptor(descriptor, scan, 0)?;
        let mut candidates: Vec<ObservedImage> = resolved
            .into_iter()
            .filter(|image| is_amd64(&image.platform))
            .collect();
        candidates.sort_by(|left, right| {
            (&left.image_id, left.manifest_digest.as_deref())
                .cmp(&(&right.image_id, right.manifest_digest.as_deref()))
        });
        candidates.dedup_by(|left, right| {
            left.image_id == right.image_id && left.manifest_digest == right.manifest_digest
        });
        let observed = match candidates.len() {
            0 => continue,
            1 => candidates.remove(0),
            _ => bail!("Docker archive maps one reference to several amd64 images"),
        };
        let manifest = observed
            .manifest_digest
            .clone()
            .ok_or_else(|| anyhow!("Docker archive OCI image has no manifest digest"))?;
        match amd64.insert(observed.image_id.clone(), manifest.clone()) {
            Some(existing) => ensure!(
                existing == manifest,
                "Docker archive maps one image config to several OCI manifests"
            ),
            None => {}
        }
        if let Some(alias) = descriptor
            .annotations
            .get("org.opencontainers.image.ref.name")
        {
            // Real Docker 29 archives carry short reference names such as `17-alpine`; only a
            // complete Docker tag can serve as a release alias here.
            if validate_alias(alias).is_ok() {
                ensure!(
                    !by_alias.contains_key(alias),
                    "Docker archive repeats an OCI tag"
                );
                by_alias.insert(alias.clone(), observed);
            }
        }
    }
    Ok(OciScan { by_alias, amd64 })
}

fn resolve_descriptor(
    descriptor: &OciDescriptor,
    scan: &Scan,
    depth: u8,
) -> Result<Vec<ObservedImage>> {
    ensure!(depth <= 4, "Docker archive OCI index is nested too deeply");
    match descriptor.media_type.as_str() {
        "application/vnd.oci.image.manifest.v1+json"
        | "application/vnd.docker.distribution.manifest.v2+json" => {
            let name = blob_name(&descriptor.digest)?;
            let data = scan.blobs.get(&name).ok_or_else(|| {
                anyhow!("Docker archive is missing an OCI image manifest")
            })?;
            verify_blob(&name, data)?;
            let manifest: OciManifest = serde_json::from_slice(data)
                .context("Docker archive OCI image manifest is not valid JSON")?;
            let config = blob_name(&manifest.config.digest)?;
            ensure!(
                scan.files.contains_key(&config),
                "Docker archive is missing an OCI image config"
            );
            if let Some(data) = scan.blobs.get(&config) {
                verify_blob(&config, data)?;
            }
            for layer in &manifest.layers {
                let blob = blob_name(&layer.digest)?;
                ensure!(
                    scan.files.contains_key(&blob),
                    "Docker archive is missing an OCI layer"
                );
            }
            Ok(vec![ObservedImage {
                image_id: normalized_digest(&manifest.config.digest)?,
                manifest_digest: Some(normalized_digest(&descriptor.digest)?),
                platform: descriptor.platform.clone(),
            }])
        }
        "application/vnd.oci.image.index.v1+json"
        | "application/vnd.docker.distribution.manifest.list.v2+json" => {
            let name = blob_name(&descriptor.digest)?;
            let data = scan.blobs.get(&name).ok_or_else(|| {
                anyhow!("Docker archive is missing an OCI image index")
            })?;
            verify_blob(&name, data)?;
            let index: OciIndex = serde_json::from_slice(data)
                .context("Docker archive OCI image index is not valid JSON")?;
            let mut images = Vec::new();
            for child in &index.manifests {
                if is_attestation(&child.annotations) || is_unknown_platform(&child.platform) {
                    continue;
                }
                if !is_amd64(&child.platform) {
                    continue;
                }
                images.extend(resolve_descriptor(child, scan, depth + 1)?);
            }
            Ok(images)
        }
        _ => bail!("Docker archive uses an unsupported OCI manifest media type"),
    }
}

/// Cross-check the legacy and OCI representations Docker 25+ writes into one archive.
fn hybrid_images(
    legacy_raw: &[u8],
    index_raw: &[u8],
    layout_raw: &[u8],
    scan: &Scan,
) -> Result<Layout> {
    let mut legacy = legacy_images(legacy_raw, scan)?;
    let oci = oci_scan(index_raw, layout_raw, scan)?;
    ensure!(
        legacy.images.len() == oci.amd64.len(),
        "Docker archive OCI representation does not cover exactly the release images"
    );
    for (alias, observed) in legacy.images.iter_mut() {
        let manifest = oci.amd64.get(&observed.image_id).ok_or_else(|| {
            anyhow!("Docker archive OCI representation is missing the image config for {alias}")
        })?;
        observed.manifest_digest = Some(manifest.clone());
    }
    Ok(Layout {
        format: ArchiveFormat::DockerHybrid,
        images: legacy.images,
    })
}

fn blob_name(digest: &str) -> Result<String> {
    let hex = digest
        .strip_prefix("sha256:")
        .ok_or_else(|| anyhow!("Docker archive blob digest is not sha256"))?;
    ensure!(
        hex.len() == 64 && hex.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()),
        "Docker archive blob digest is malformed"
    );
    Ok(format!("blobs/sha256/{hex}"))
}

fn normalized_digest(digest: &str) -> Result<String> {
    blob_name(digest)?;
    Ok(digest.to_ascii_lowercase())
}

fn verify_blob(name: &str, data: &[u8]) -> Result<()> {
    let hex = name.rsplit('/').next().unwrap_or_default();
    let actual = hex::encode(Sha256::digest(data));
    ensure!(actual == hex, "Docker archive OCI blob does not match its digest");
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// Runtime verification
// ---------------------------------------------------------------------------------------------

/// Read the protected deployment environment next to `compose.yaml`.
///
/// The file is generated once by [`crate::provisioning::environment`] and must be owner-only.
pub fn deployment_env(root: &Path) -> Result<BTreeMap<String, String>> {
    let path = root.join(ENV_FILE);
    let meta = fs::symlink_metadata(&path)
        .with_context(|| format!("Missing {ENV_FILE} next to {COMPOSE_FILE}"))?;
    ensure!(meta.file_type().is_file(), "{ENV_FILE} is not a regular file");
    ensure!(
        meta.len() > 0 && meta.len() <= ENV_LIMIT,
        "{ENV_FILE} has an unexpected size"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            meta.permissions().mode() & 0o077 == 0,
            "{ENV_FILE} must not be accessible to group or other users"
        );
    }
    let text = fs::read_to_string(&path)
        .with_context(|| format!("Could not read {ENV_FILE} as UTF-8"))?;
    let mut values = BTreeMap::new();
    for (index, line) in text.lines().enumerate() {
        if line.is_empty() {
            continue;
        }
        let number = index + 1;
        ensure!(
            !line.contains('\r') && !line.contains('\0'),
            "{ENV_FILE} line {number} contains a control character"
        );
        ensure!(
            !line.trim_start().starts_with('#'),
            "{ENV_FILE} line {number} is not a KEY=VALUE entry"
        );
        let (key, value) = line
            .split_once('=')
            .ok_or_else(|| anyhow!("{ENV_FILE} line {number} is not a KEY=VALUE entry"))?;
        ensure!(
            is_env_key(key),
            "{ENV_FILE} line {number} has an invalid key"
        );
        ensure!(
            crate::provisioning::ENV_KEYS.contains(&key)
                || crate::provisioning::OPTIONAL_ENV_KEYS.contains(&key),
            "{ENV_FILE} contains the unexpected key {key}"
        );
        ensure!(
            value.bytes().all(|b| b.is_ascii_graphic()),
            "{ENV_FILE} value for {key} contains whitespace or control characters"
        );
        ensure!(
            values.insert(key.to_string(), value.to_string()).is_none(),
            "{ENV_FILE} repeats {key}"
        );
    }
    Ok(values)
}

/// Validate the same version-string shape used by release manifests.
pub fn valid_release_version_label(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b".+-".contains(&byte))
}

/// Release versions whose containers may legitimately carry a data-service label.
///
/// The history file is written only by the app-only update transaction. When it is
/// absent (legacy installations before the first update) only the current manifest
/// version is accepted.
pub fn allowed_data_release_versions(root: &Path, current_version: &str) -> Result<BTreeSet<String>> {
    ensure!(
        valid_release_version_label(current_version),
        "Current release version is invalid"
    );
    let path = root.join(RELEASE_VERSIONS_FILE);
    match fs::symlink_metadata(&path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            Ok(BTreeSet::from([current_version.to_string()]))
        }
        Err(error) => Err(error.into()),
        Ok(_) => {
            crate::registry::no_links(&path)?;
            let values: Vec<String> = crate::registry::read_json(&path)?;
            ensure!(
                !values.is_empty() && values.len() <= MAX_RELEASE_VERSIONS,
                "Release version history has an unexpected entry count"
            );
            let mut allowed = BTreeSet::new();
            for value in values {
                ensure!(
                    valid_release_version_label(&value),
                    "Release version history contains an invalid version"
                );
                ensure!(allowed.insert(value), "Release version history repeats a version");
            }
            ensure!(
                allowed.contains(current_version),
                "Release version history does not contain the current version"
            );
            Ok(allowed)
        }
    }
}

/// Whether the protected update-secret file exists in this installation root.
pub fn update_secret_enabled(root: &Path) -> Result<bool> {
    let path = root.join(UPDATE_SECRET_FILE);
    match fs::symlink_metadata(&path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
        Ok(metadata) => {
            crate::registry::no_links(&path)?;
            ensure!(
                metadata.file_type().is_file() && !metadata.file_type().is_symlink(),
                "Update secret path must be a regular file"
            );
            ensure!(
                metadata.len() > 0 && metadata.len() <= 64 * 1024,
                "Update secret file has an unexpected size"
            );
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                ensure!(
                    metadata.permissions().mode() & 0o077 == 0,
                    "Update secret file is accessible to group or other users"
                );
            }
            Ok(true)
        }
    }
}

pub fn expected_app_secret_mount_count(root: &Path) -> Result<usize> {
    Ok(crate::provisioning::RUNTIME_SECRET_FILES.len() + 2 * usize::from(update_secret_enabled(root)?))
}

fn verify_app_secret_mounts_with(mounts: &[Value], update_secret: bool) -> Result<()> {
    let mut expected: BTreeSet<String> = crate::provisioning::RUNTIME_SECRET_FILES
        .iter()
        .map(|(_, name)| crate::provisioning::secret_file_destination(name))
        .collect();
    if update_secret {
        expected.insert(UPDATE_SECRET_DESTINATION.to_string());
        expected.insert("/run/factorix-update".to_string());
    }
    let mut seen = BTreeSet::new();
    for mount in mounts {
        if mount["Type"].as_str() == Some("bind") {
            let destination = mount["Destination"]
                .as_str()
                .ok_or_else(|| anyhow!("Secret bind mount has no destination"))?;
            ensure!(
                expected.contains(destination),
                "Unexpected bind mount in app container"
            );
            let source = mount["Source"]
                .as_str()
                .ok_or_else(|| anyhow!("Secret file mount has no host source"))?;
            let normalized = source.replace('\\', "/");
            if destination == "/run/factorix-update" {
                ensure!(normalized.ends_with("/update-control"), "Unexpected update control directory");
            } else if destination == UPDATE_SECRET_DESTINATION {
                ensure!(
                    normalized.ends_with(&format!("/{UPDATE_SECRET_FILE}")),
                    "Update secret mount source does not end with the fixed update-secret path"
                );
            } else {
                let name = crate::provisioning::RUNTIME_SECRET_FILES
                    .iter()
                    .find(|(_, name)| crate::provisioning::secret_file_destination(name) == destination)
                    .map(|(_, name)| *name)
                    .ok_or_else(|| anyhow!("Unexpected secret bind mount destination"))?;
                ensure!(
                    normalized.ends_with(&format!("/runtime-secrets/{name}")),
                    "Secret file mount source does not end with the fixed runtime-secrets path"
                );
            }
            ensure!(
                mount["RW"].as_bool() == Some(false),
                "Secret file mount must be read-only"
            );
            ensure!(
                seen.insert(destination.to_string()),
                "Duplicate app secret mount destination"
            );
        }
    }
    ensure!(
        seen == expected,
        "App container does not mount exactly the expected runtime secret files"
    );
    Ok(())
}

/// Verify the packaged app has exactly the five read-only secret bind mounts.
#[cfg(test)]
fn verify_app_secret_mounts(mounts: &[Value]) -> Result<()> {
    verify_app_secret_mounts_with(mounts, false)
}

/// Verify app mounts, additionally requiring update-secret when its file exists.
pub fn verify_app_secret_mounts_for(root: &Path, mounts: &[Value]) -> Result<()> {
    verify_app_secret_mounts_with(mounts, update_secret_enabled(root)?)
}

fn verify_app_secret_env(info: &Value, update_secret: bool, instance_id: &str) -> Result<BTreeMap<String, String>> {
    let entries = info["Config"]["Env"]
        .as_array()
        .ok_or_else(|| anyhow!("App container environment is unavailable"))?;
    let forbidden_exact = [
        "FACTORIX_RABBITMQ_PASSWORD",
        "TAOS_ROOT_PASSWORD",
    ];
    let forbidden_prefixes = [
        "POSTGRES_",
        "FACTORIX_ADMIN_DATABASE_",
        "FACTORIX_MIGRATION_DATABASE_",
        "FACTORIX_DB_",
    ];
    let mut env = BTreeMap::new();
    for raw in entries {
        let line = raw
            .as_str()
            .ok_or_else(|| anyhow!("App container environment has a non-string entry"))?;
        let (key, value) = line
            .split_once('=')
            .ok_or_else(|| anyhow!("App container environment entry is malformed"))?;
        ensure!(
            env.insert(key.to_string(), value.to_string()).is_none(),
            "App container environment repeats {key}"
        );
    }
    let mut allowed_file_keys: BTreeSet<String> = crate::provisioning::RUNTIME_SECRET_FILES
        .iter()
        .map(|(key, _)| format!("{key}_FILE"))
        .collect();
    if update_secret {
        allowed_file_keys.insert("FACTORIX_UPDATE_SECRET_FILE".to_string());
    }
    for (key, value) in &env {
        let direct_forbidden = matches!(
            key.as_str(),
            "FACTORIX_DATABASE_URL"
                | "FACTORIX_RABBITMQ_URL"
                | "FACTORIX_TDENGINE_DSN"
                | "FACTORIX_DATA_KEY"
                | "FACTORIX_BOOTSTRAP_TOKEN"
        ) || forbidden_exact.contains(&key.as_str())
            || forbidden_prefixes
                .iter()
                .any(|prefix| key.starts_with(prefix));
        let runtime_database_direct = key.starts_with("FACTORIX_DATABASE_")
            && key != "FACTORIX_DATABASE_URL_FILE";
        ensure!(
            !direct_forbidden && !runtime_database_direct,
            "App container must not receive direct credential variable"
        );
        if key.ends_with("_FILE") {
            ensure!(
                allowed_file_keys.contains(key),
                "App container receives an unexpected *_FILE credential variable"
            );
        }
        if key.starts_with("FACTORIX_UPDATE_") {
            ensure!(
                update_secret,
                "App container receives an update variable without an update secret"
            );
            match key.as_str() {
                "FACTORIX_UPDATE_SECRET_FILE" => ensure!(
                    value == UPDATE_SECRET_DESTINATION,
                    "App container update secret reference differs from the fixed destination"
                ),
                "FACTORIX_UPDATE_INSTANCE_ID" => ensure!(
                    value == instance_id,
                    "App container update instance identity differs from the installation"
                ),
                _ => bail!("App container receives an unexpected update variable"),
            }
        }
    }
    for (key, name) in crate::provisioning::RUNTIME_SECRET_FILES {
        let file_key = format!("{key}_FILE");
        let expected = crate::provisioning::secret_file_destination(name);
        ensure!(
            env.get(&file_key).map(String::as_str) == Some(expected.as_str()),
            "App container is missing the expected {file_key} mount reference"
        );
    }
    if update_secret {
        ensure!(
            env.get("FACTORIX_UPDATE_SECRET_FILE").map(String::as_str)
                == Some(UPDATE_SECRET_DESTINATION),
            "App container is missing the expected FACTORIX_UPDATE_SECRET_FILE reference"
        );
        ensure!(
            env.get("FACTORIX_UPDATE_INSTANCE_ID").map(String::as_str) == Some(instance_id),
            "App container is missing the expected FACTORIX_UPDATE_INSTANCE_ID value"
        );
    }
    Ok(env)
}

/// Verify app container environment and bind mounts for a secret-file-enabled installation.
#[cfg(test)]
fn verify_app_secret_container(info: &Value) -> Result<()> {
    verify_app_secret_env(info, false, "")?;
    let mounts = info["Mounts"]
        .as_array()
        .ok_or_else(|| anyhow!("App container mount metadata is unavailable"))?;
    verify_app_secret_mounts(mounts)
}

/// Verify app container environment and bind mounts, allowing update-secret when its file exists.
pub fn verify_app_secret_container_for(root: &Path, info: &Value, instance_id: &str) -> Result<()> {
    let update_secret = update_secret_enabled(root)?;
    verify_app_secret_env(info, update_secret, instance_id)?;
    let mounts = info["Mounts"]
        .as_array()
        .ok_or_else(|| anyhow!("App container mount metadata is unavailable"))?;
    verify_app_secret_mounts_with(mounts, update_secret)
}

/// Verify the running project's identity, data services, app role and readiness.
///
/// `root` is the persisted deployment directory: `compose.yaml` and `installation.env` are read
/// from it. The returned JSON never contains a credential.
pub fn verify_runtime(
    docker: &Docker,
    root: &Path,
    project: &str,
    manifest: &Manifest,
    url: &str,
) -> Result<Value> {
    verify_runtime_mode(docker, root, project, manifest, url, false)
}

pub(crate) fn verify_runtime_mode(
    docker: &Docker,
    root: &Path,
    project: &str,
    manifest: &Manifest,
    url: &str,
    preflight: bool,
) -> Result<Value> {
    manifest.validate()?;
    validate_project(project)?;
    let compose = root.join(COMPOSE_FILE);
    let meta = fs::symlink_metadata(&compose)
        .with_context(|| format!("Deployment has no {COMPOSE_FILE}"))?;
    ensure!(meta.file_type().is_file(), "{COMPOSE_FILE} is not a regular file");
    ensure!(
        root.join(ENV_FILE).is_file(),
        "Deployment has no {ENV_FILE}; it was not provisioned"
    );

    let base = parse_url(url)?;
    let secure = base.scheme() == "https";
    let expected_port = base
        .port_or_known_default()
        .ok_or_else(|| anyhow!("Deployment URL has no port"))?;

    let env = deployment_env(root)?;
    let app_secret_files = crate::provisioning::app_secret_files_enabled(&env)?;
    if app_secret_files {
        crate::provisioning::verify_runtime_secret_files(root, &env)?;
    }
    let recorded_project = required(&env, "FX_PROJECT_NAME")?;
    ensure!(
        recorded_project == project,
        "{ENV_FILE} belongs to a different project"
    );
    ensure!(
        required(&env, "FX_RELEASE_VERSION")? == manifest.version,
        "Deployment was provisioned for another release"
    );
    ensure!(
        required(&env, "FX_NETWORK_NAME")? == format!("{project}-net"),
        "{ENV_FILE} does not name the project network"
    );
    for (key, suffix) in [
        ("FX_PG_VOLUME", "pg-data"),
        ("FX_RMQ_VOLUME", "rmq-data"),
        ("FX_TD_VOLUME", "td-data"),
        ("FX_TD_LOG_VOLUME", "td-log"),
        ("FX_APP_VOLUME", "app-data"),
    ] {
        ensure!(
            required(&env, key)? == format!("{project}-{suffix}"),
            "{ENV_FILE} does not name the project resource for {key}"
        );
    }
    let instance_id = required(&env, "FX_INSTANCE_ID")?;
    let provisioning_id = required(&env, "FX_PROVISIONING_ID")?;
    ensure!(
        uuid::Uuid::parse_str(provisioning_id).is_ok(),
        "{ENV_FILE} has an invalid provisioning identity"
    );

    docker.check_identity()?;

    let mut services = Map::new();
    let mut checks = Map::new();
    let mut pending = false;
    let mut containers: BTreeMap<&str, String> = BTreeMap::new();
    let mut healthy: BTreeMap<&str, bool> = BTreeMap::new();
    let mut images_ok = true;
    let allowed_release_versions = allowed_data_release_versions(root, &manifest.version)?;

    for service in SERVICES {
        let image = manifest
            .images
            .get(*service)
            .ok_or_else(|| anyhow!("Release manifest has no {service} image"))?;
        let found = compose_container(docker, root, project, *service)?;
        let Some(container) = found else {
            pending = true;
            images_ok = false;
            services.insert(service.to_string(), json!({"present": false}));
            checks.insert(
                format!("{service}_container"),
                json!({"ok": false, "pending": true, "detail": "container not created"}),
            );
            continue;
        };
        let inspect = docker.json(&["inspect", "--type", "container", &container])?;
        let info = inspect
            .get(0)
            .ok_or_else(|| anyhow!("Docker returned no container metadata"))?;
        let running = info["State"]["Running"].as_bool().unwrap_or(false);
        let health = info["State"]["Health"]["Status"].as_str().unwrap_or("");
        let image_id = info["Image"].as_str().unwrap_or("");
        let alias = info["Config"]["Image"].as_str().unwrap_or("");
        let labels = &info["Config"]["Labels"];

        ensure!(
            image.matches_engine_id(image_id),
            "Container {service} runs a different image than the release manifest"
        );
        ensure!(
            same_alias(alias, &image.alias),
            "Container {service} was created from a different image tag"
        );
        ensure!(
            labels["com.factorix.managed"].as_str() == Some("true"),
            "Container {service} is not managed by this installer"
        );
        ensure!(
            labels["com.factorix.instance-id"].as_str() == Some(instance_id),
            "Container {service} belongs to another installation"
        );
        ensure!(
            labels["com.factorix.provisioning-id"].as_str() == Some(provisioning_id),
            "Container {service} belongs to another provisioning operation"
        );
        let release_label = labels["com.factorix.release-version"]
            .as_str()
            .unwrap_or("");
        if *service == "app" {
            ensure!(
                release_label == manifest.version.as_str(),
                "Container {service} runs another release"
            );
        } else {
            ensure!(
                allowed_release_versions.contains(release_label),
                "Container {service} runs another release"
            );
        }
        if !running {
            pending = true;
        }
        let healthy_now = running && (health.is_empty() || health == "healthy");
        if !healthy_now {
            pending = true;
        }
        services.insert(
            service.to_string(),
            json!({
                "present": true,
                "running": running,
                "health": if health.is_empty() { Value::Null } else { Value::String(health.to_string()) },
                "image": alias,
                "image_id": image_id,
            }),
        );
        if running {
            containers.insert(*service, container);
        }
        healthy.insert(*service, healthy_now);

        if *service == "app" {
            if app_secret_files {
                verify_app_secret_container_for(root, info, instance_id)?;
                checks.insert(
                    "app_secret_files".to_string(),
                    json!({"ok": true, "mounts": crate::provisioning::RUNTIME_SECRET_FILES.len()}),
                );
            }
            let key = if secure { "8443/tcp" } else { "8080/tcp" };
            let published_port = expected_port.to_string();
            let published = info["HostConfig"]["PortBindings"][key]
                .as_array()
                .map(|bindings| {
                    bindings.iter().any(|binding| {
                        binding["HostPort"].as_str() == Some(published_port.as_str())
                    })
                })
                .unwrap_or(false);
            ensure!(
                published,
                "App container is not published on the deployment URL port"
            );
        }
    }
    checks.insert("images".to_string(), json!({"ok": images_ok}));
    if !images_ok {
        pending = true;
    }

    // Authenticated PostgreSQL probe: the password travels on stdin, never in argv.
    let mut actual_head = String::new();
    if let Some(container) = containers.get("postgres").filter(|_| healthy["postgres"]) {
        let user = required(&env, "POSTGRES_USER")?;
        let database = required(&env, "POSTGRES_DB")?;
        let password = required(&env, "POSTGRES_PASSWORD")?;
        ensure!(
            !password.contains('\n') && !password.contains('\r'),
            "PostgreSQL credential is not a single line"
        );
        let script = r#"set -eu
IFS= read -r pw
PGPASSWORD="$pw" psql -h 127.0.0.1 -U "$1" -d "$2" -v ON_ERROR_STOP=1 -tA -F '|' -c 'SELECT current_user, current_database(), (SELECT version_num FROM alembic_version)'
"#;
        let input = format!("{password}\n");
        let output = exec(docker, container, script, &[user, database], Some(input.as_bytes()), 60)
            .context("Authenticated PostgreSQL probe failed")?;
        let line = output
            .lines()
            .filter(|line| !line.trim().is_empty())
            .last()
            .ok_or_else(|| anyhow!("PostgreSQL probe returned no row"))?;
        let fields: Vec<&str> = line.split('|').collect();
        ensure!(fields.len() == 3, "PostgreSQL probe returned an unexpected row");
        ensure!(fields[0] == user, "PostgreSQL probe authenticated as another role");
        ensure!(fields[1] == database, "PostgreSQL probe reached another database");
        actual_head = fields[2].trim().to_string();
        if actual_head != manifest.alembic_head {
            pending = true;
            checks.insert(
                "postgres".to_string(),
                json!({"ok": false, "pending": true, "alembic_head": actual_head, "expected": manifest.alembic_head}),
            );
        } else {
            checks.insert(
                "postgres".to_string(),
                json!({"ok": true, "alembic_head": actual_head, "expected": manifest.alembic_head}),
            );
        }
    } else {
        pending = true;
        checks.insert(
            "postgres".to_string(),
            json!({"ok": false, "pending": true, "detail": "container not healthy"}),
        );
    }

    // Authenticated RabbitMQ probe through the app container: Python reads the credential from
    // stdin and performs a management API request over the project network.
    if let (Some(_), Some(app)) = (containers.get("rabbitmq"), containers.get("app")) {
        if healthy["rabbitmq"] && healthy["app"] {
            let user = required(&env, "FACTORIX_RABBITMQ_USER")?;
            let password = required(&env, "FACTORIX_RABBITMQ_PASSWORD")?;
            ensure!(
                !user.contains('\n') && !password.contains('\n'),
                "RabbitMQ credential is not a single line"
            );
            let script = r#"import base64,sys,urllib.request
raw = sys.stdin.readline().strip()
request = urllib.request.Request("http://rabbitmq:15672/api/overview")
request.add_header("Authorization", "Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii"))
with urllib.request.urlopen(request, timeout=10) as response:
    sys.stdout.write(response.read(262144).decode("utf-8", "replace"))
"#;
            let input = format!("{user}:{password}\n");
            let argv: Vec<OsString> = vec![
                "exec".into(),
                "-i".into(),
                app.clone().into(),
                "python3".into(),
                "-c".into(),
                script.into(),
            ];
            let output = docker
                .run_os(&argv, Some(input.as_bytes()), 60)
                .context("Authenticated RabbitMQ probe failed")?;
            let overview: Value = serde_json::from_str(&output)
                .context("RabbitMQ management API returned an unexpected body")?;
            let version = overview["rabbitmq_version"]
                .as_str()
                .or_else(|| overview["product_version"].as_str())
                .filter(|value| !value.is_empty())
                .ok_or_else(|| anyhow!("RabbitMQ management API reported no version"))?;
            checks.insert("rabbitmq".to_string(), json!({"ok": true, "version": version}));
        } else {
            pending = true;
            checks.insert(
                "rabbitmq".to_string(),
                json!({"ok": false, "pending": true, "detail": "container not healthy"}),
            );
        }
    } else {
        pending = true;
        checks.insert(
            "rabbitmq".to_string(),
            json!({"ok": false, "pending": true, "detail": "app container unavailable for the authenticated probe"}),
        );
    }

    // Authenticated TDengine probe: password on stdin, curl config on stdin.
    if let Some(container) = containers.get("tdengine").filter(|_| healthy["tdengine"]) {
        let password = required(&env, "TAOS_ROOT_PASSWORD")?;
        ensure!(
            !password.contains('\n') && !password.contains('\r'),
            "TDengine credential is not a single line"
        );
        let script = r#"set -eu
IFS= read -r pw
printf 'user = "root:%s"\n' "$pw" | curl -fsS -K - --max-time 10 -H 'Content-Type: text/plain' --data-binary 'select server_version()' http://127.0.0.1:6041/rest/sql
"#;
        let input = format!("{password}\n");
        let output = exec(docker, container, script, &[], Some(input.as_bytes()), 40)
            .context("Authenticated TDengine probe failed")?;
        let body: Value = serde_json::from_str(&output)
            .context("TDengine REST API returned an unexpected body")?;
        ensure!(
            body["code"].as_i64() == Some(0),
            "TDengine rejected the authenticated probe"
        );
        let version = body["data"]
            .get(0)
            .and_then(|row| row.get(0))
            .and_then(|value| value.as_str())
            .filter(|value| !value.is_empty())
            .ok_or_else(|| anyhow!("TDengine reported no server version"))?;
        checks.insert("tdengine".to_string(), json!({"ok": true, "version": version}));
    } else {
        pending = true;
        checks.insert(
            "tdengine".to_string(),
            json!({"ok": false, "pending": true, "detail": "container not healthy"}),
        );
    }

    // App identity, role and readiness over TLS pinned to the app's own public certificate.
    let mut initialized: Option<bool> = None;
    let mut role: Option<String> = None;
    if preflight {
        let app = containers.get("app").filter(|_| healthy["app"])
            .context("Candidate is not ready for read-only verification")?;
        let proof = docker.run(
            &["exec", app, "python", "-m", "factorix.platform.update_gate", "--check"],
            None, 10,
        )?;
        ensure!(proof.trim() == manifest.version, "Candidate gate proof differs from release");
        checks.insert("app".into(), json!({"preflight": true, "writers": "held"}));
    } else if let Some(app) = containers.get("app").filter(|_| healthy["app"]) {
        let mut app_check = json!({"ok": false});
        let mut certificate_fingerprint: Option<String> = None;

        let client = if secure {
            let pem = docker
                .run(&["exec", app.as_str(), "cat", "/data/tls/server.crt"], None, 30)
                .ok()
                .filter(|pem| pem.contains("-----BEGIN CERTIFICATE-----"));
            let fingerprint = docker
                .run(&["exec", app.as_str(), "cat", "/data/tls/fingerprint.sha256"], None, 30)
                .ok()
                .map(|value| value.trim().to_ascii_lowercase())
                .filter(|value| value.len() == 64);
            match (pem, fingerprint) {
                (Some(pem), Some(fingerprint)) => {
                    let der = pem_der(&pem)?;
                    let actual = hex::encode(Sha256::digest(&der));
                    ensure!(
                        actual == fingerprint,
                        "Pinned app certificate does not match the runtime TLS identity"
                    );
                    certificate_fingerprint = Some(actual);
                    Some(pinned_client(&pem)?)
                }
                _ => {
                    pending = true;
                    app_check["pending"] = json!(true);
                    app_check["detail"] = json!("TLS identity is not available yet");
                    None
                }
            }
        } else {
            Some(pinned_client("")?)
        };

        if let Some(client) = client {
            let live_url = format!("{}/health/live", base.as_str().trim_end_matches('/'));
            let ready_url = format!("{}/health/ready?verbose=1", base.as_str().trim_end_matches('/'));

            let mut live_ok = false;
            match fetch(&client, &live_url) {
                Ok((status, body)) => {
                    ensure!(status == 200, "App liveness probe failed with status {status}");
                    let value: Value = serde_json::from_slice(&body)
                        .context("App liveness probe returned an unexpected body")?;
                    live_ok = value["status"].as_str() == Some("live");
                    ensure!(live_ok, "App liveness probe did not report live");
                    app_check["live"] = json!("live");
                }
                Err(error) if transient(&error) => {
                    pending = true;
                    app_check["pending"] = json!(true);
                    app_check["detail"] = json!("app is not answering yet");
                }
                Err(error) => return Err(error.context("App liveness probe failed")),
            }

            if live_ok {
                match fetch(&client, &ready_url) {
                    Ok((status, body)) => {
                        let value: Value = serde_json::from_slice(&body)
                            .context("App readiness probe returned an unexpected body")?;
                        if status == 200 {
                            ensure!(
                                value["status"].as_str() == Some("ready"),
                                "App readiness probe did not report ready"
                            );
                            if let Some(reported) = value["role"].as_str() {
                                let reported = reported.to_ascii_uppercase();
                                ensure!(
                                    reported == "EDGE" || reported == "CENTER",
                                    "App reported an unknown installation role"
                                );
                                role = Some(reported);
                            }
                            initialized = value["initialized"].as_bool();
                            if let Some(processes) = value["processes"].as_array() {
                                for process in processes {
                                    if process["health"].as_str() == Some("DOWN") {
                                        pending = true;
                                    }
                                }
                                app_check["processes"] = Value::Array(
                                    processes
                                        .iter()
                                        .map(|process| {
                                            json!({
                                                "role": process["role"],
                                                "health": process["health"],
                                                "fresh": process["fresh"],
                                            })
                                        })
                                        .collect(),
                                );
                            }
                            if initialized == Some(false) {
                                app_check["detail"] = json!("awaiting the first-run setup");
                            }
                            app_check["ready"] = json!("ready");
                            app_check["role"] = json!(role.as_deref());
                            app_check["ok"] = json!(initialized.is_some());
                            if initialized.is_none() {
                                pending = true;
                            }
                        } else {
                            let code = value["error"]["code"].as_str().unwrap_or("");
                            ensure!(
                                matches!(code, "ACQUISITION_DOWN" | "INGESTION_DOWN" | "EDGE_DOWN"),
                                "App readiness probe failed with status {status}"
                            );
                            pending = true;
                            app_check["pending"] = json!(true);
                            app_check["detail"] = json!(code);
                            if let Some(processes) = value["error"]["processes"].as_array() {
                                app_check["processes"] = Value::Array(
                                    processes
                                        .iter()
                                        .map(|process| {
                                            json!({
                                                "role": process["role"],
                                                "health": process["health"],
                                                "fresh": process["fresh"],
                                            })
                                        })
                                        .collect(),
                                );
                            }
                        }
                    }
                    Err(error) if transient(&error) => {
                        pending = true;
                        app_check["pending"] = json!(true);
                        app_check["detail"] = json!("readiness probe is not answerable yet");
                    }
                    Err(error) => return Err(error.context("App readiness probe failed")),
                }
            }

            if let Some(fingerprint) = certificate_fingerprint {
                app_check["certificate_fingerprint"] = json!(fingerprint);
            }
            app_check["url"] = json!(base.as_str());
            checks.insert("app".to_string(), app_check);
        } else {
            checks.insert("app".to_string(), app_check);
        }
    } else {
        pending = true;
        checks.insert(
            "app".to_string(),
            json!({"ok": false, "pending": true, "detail": "container not healthy"}),
        );
    }

    let state = if pending {
        "VERIFICATION_INCOMPLETE"
    } else if preflight {
        "CANDIDATE_PREFLIGHT"
    } else if initialized == Some(false) {
        "AWAITING_FIRST_RUN"
    } else {
        "READY"
    };

    Ok(json!({
        "state": state,
        "role": role,
        "initialized": initialized,
        "project": project,
        "version": manifest.version.as_str(),
        "source_commit": manifest.source_commit,
        "alembic_head": manifest.alembic_head,
        "observed_alembic_head": if actual_head.is_empty() { Value::Null } else { Value::String(actual_head) },
        "url": base.as_str(),
        "services": Value::Object(services),
        "checks": Value::Object(checks),
    }))
}

fn is_env_key(key: &str) -> bool {
    !key.is_empty()
        && key.len() <= 64
        && key
            .bytes()
            .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_')
        && (key.as_bytes()[0].is_ascii_uppercase() || key.as_bytes()[0] == b'_')
}

pub fn validate_project(project: &str) -> Result<()> {
    ensure!(
        !project.is_empty()
            && project.len() <= 48
            && project
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
            && (project.as_bytes()[0].is_ascii_lowercase() || project.as_bytes()[0].is_ascii_digit())
            && !project.starts_with('-')
            && !project.ends_with('-')
            && !project.contains("--"),
        "Project name is not a safe container project name"
    );
    Ok(())
}

fn required<'a>(env: &'a BTreeMap<String, String>, key: &str) -> Result<&'a str> {
    env.get(key)
        .map(|value| value.as_str())
        .filter(|value| !value.is_empty())
        .ok_or_else(|| anyhow!("{ENV_FILE} is missing {key}"))
}

fn compose_container(
    docker: &Docker,
    root: &Path,
    project: &str,
    service: &str,
) -> Result<Option<String>> {
    let output = docker.compose(root, project, &["ps", "-q", service], 30)?;
    let ids: Vec<&str> = output
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    if ids.is_empty() {
        return Ok(None);
    }
    ensure!(
        ids.len() == 1,
        "Project has more than one {service} container; refusing to verify an ambiguous deployment"
    );
    let id = ids[0];
    ensure!(
        (12..=64).contains(&id.len())
            && id.bytes().all(|b| b.is_ascii_hexdigit()),
        "Compose reported an unexpected container identifier"
    );
    Ok(Some(id.to_string()))
}

fn same_alias(left: &str, right: &str) -> bool {
    canonical_alias(left) == canonical_alias(right)
}

fn canonical_alias(value: &str) -> String {
    let mut value = value.trim();
    if let Some(rest) = value.strip_prefix("docker.io/") {
        value = rest;
    } else if let Some(rest) = value.strip_prefix("index.docker.io/") {
        value = rest;
    }
    if let Some(rest) = value.strip_prefix("library/") {
        value = rest;
    }
    value.to_string()
}

fn exec(
    docker: &Docker,
    container: &str,
    script: &str,
    args: &[&str],
    input: Option<&[u8]>,
    seconds: u64,
) -> Result<String> {
    let mut argv: Vec<OsString> = vec![
        "exec".into(),
        "-i".into(),
        container.into(),
        "sh".into(),
        "-c".into(),
        script.into(),
        "_".into(),
    ];
    argv.extend(args.iter().map(|value| OsString::from(*value)));
    docker.run_os(&argv, input, seconds)
}

fn parse_url(url: &str) -> Result<reqwest::Url> {
    let parsed = reqwest::Url::parse(url).context("Deployment URL is not valid")?;
    ensure!(
        matches!(parsed.scheme(), "http" | "https"),
        "Deployment URL must use http or https"
    );
    ensure!(
        parsed.username().is_empty() && parsed.password().is_none(),
        "Deployment URL must not embed credentials"
    );
    ensure!(
        parsed.path() == "/" || parsed.path().is_empty(),
        "Deployment URL must not carry a path"
    );
    ensure!(
        parsed.query().is_none() && parsed.fragment().is_none(),
        "Deployment URL must not carry a query or fragment"
    );
    ensure!(parsed.host_str().is_some(), "Deployment URL must include a host");
    Ok(parsed)
}

fn pinned_client(pem: &str) -> Result<reqwest::blocking::Client> {
    let mut builder = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(20))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("factorixctl-verify");
    if !pem.is_empty() {
        // Never fall back to a public CA bundle: this deployment is validated solely against the
        // certificate the app container generated for itself.
        builder = builder
            .tls_built_in_root_certs(false)
            .add_root_certificate(reqwest::Certificate::from_pem(pem.as_bytes())?);
    }
    builder.build().context("Could not build the TLS-pinned client")
}

fn fetch(client: &reqwest::blocking::Client, url: &str) -> Result<(u16, Vec<u8>)> {
    let response = client.get(url).send()?;
    let status = response.status().as_u16();
    let mut body = Vec::new();
    response.take(HTTP_LIMIT).read_to_end(&mut body)?;
    Ok((status, body))
}

fn transient(error: &anyhow::Error) -> bool {
    error
        .downcast_ref::<reqwest::Error>()
        // The forwarded port can close before any HTTP response exists.
        // Retry the read-only probe within the caller's deadline. A response
        // with a wrong status, body or identity must still fail verification.
        .map(|error| {
            error.is_connect()
                || error.is_timeout()
                || (error.is_request() && error.status().is_none() && !error.is_builder())
        })
        .unwrap_or(false)
}

fn pem_der(pem: &str) -> Result<Vec<u8>> {
    const BEGIN: &str = "-----BEGIN CERTIFICATE-----";
    const END: &str = "-----END CERTIFICATE-----";
    let mut inside = false;
    let mut certificates = 0usize;
    let mut der = Vec::new();
    for line in pem.lines() {
        let line = line.trim();
        if line == BEGIN {
            ensure!(!inside, "TLS identity contains a malformed certificate");
            inside = true;
            certificates += 1;
            continue;
        }
        if line == END {
            ensure!(inside, "TLS identity contains a malformed certificate");
            inside = false;
            continue;
        }
        if inside {
            let chunk = BASE64
                .decode(line)
                .context("TLS identity contains a malformed certificate")?;
            der.extend_from_slice(&chunk);
        }
    }
    ensure!(!inside, "TLS identity contains a truncated certificate");
    ensure!(certificates == 1, "TLS identity must contain exactly one certificate");
    ensure!(!der.is_empty(), "TLS identity certificate is empty");
    Ok(der)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;
    use std::path::Path;

    #[test]
    fn closed_listener_before_http_headers_is_pending_during_startup() {
        use std::io::Read;
        use std::net::TcpListener;

        // A Docker port forward can accept TCP before the application binds
        // its HTTP socket, then close the stream without a response.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/health/live", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream.set_read_timeout(Some(std::time::Duration::from_secs(3))).unwrap();
            let mut request = [0; 2048];
            assert!(stream.read(&mut request).unwrap() > 0);
        });
        let client = pinned_client("").unwrap();
        let error = fetch(&client, &url).unwrap_err();
        server.join().unwrap();
        assert!(transient(&error), "Expected pending before headers: {error:#}");
        assert!(!transient(&anyhow!("Unexpected release identity")));
        assert!(!transient(&fetch(&client, "invalid URL").unwrap_err()));
    }

    #[test]
    fn relative_paths_stay_contained() {
        assert!(relative_path("release/manifest.json").is_ok());
        assert!(relative_path("./images/factorix-images.tar.gz").is_ok());
        assert!(relative_path("../escape").is_err());
        assert!(relative_path("/absolute").is_err());
        assert!(relative_path("a/../../b").is_err());
        assert!(relative_path("a\\b").is_err());
        assert!(relative_path("").is_err());
    }

    #[test]
    fn aliases_are_strict() {
        assert!(validate_alias("factorix-deps/postgres:17-alpine-69bacad2").is_ok());
        assert!(validate_alias("factorix-app:0.1.0-332fb1e").is_ok());
        assert!(validate_alias("Factorix-app:0.1.0").is_err());
        assert!(validate_alias("app@sha256:abc").is_err());
        assert!(validate_alias("app").is_err());
        assert!(validate_alias("app:-bad").is_err());
    }

    #[test]
    fn image_ids_are_strict() {
        let id = format!("sha256:{}", "a".repeat(64));
        assert!(validate_image_id(&id).is_ok());
        assert!(validate_image_id(&id.to_ascii_uppercase()).is_err());
        assert!(validate_image_id(&format!("sha256:{}", "a".repeat(63))).is_err());
        assert!(validate_image_id("sha256:zz").is_err());
    }

    #[test]
    fn pem_decodes_one_certificate() {
        let der = BASE64.encode(b"der-bytes");
        let pem = format!("-----BEGIN CERTIFICATE-----\n{der}\n-----END CERTIFICATE-----\n");
        assert_eq!(pem_der(&pem).unwrap(), b"der-bytes");
        assert!(pem_der("no certificate").is_err());
    }

    #[test]
    fn project_names_are_safe() {
        assert!(validate_project("factorix").is_ok());
        assert!(validate_project("fx-demo-1").is_ok());
        assert!(validate_project("factorix-332fb1e2261d46432c74cbf0c8a13cfb").is_ok());
        assert!(validate_project(&"x".repeat(49)).is_err());
        assert!(validate_project("Factorix").is_err());
        assert!(validate_project("-factorix").is_err());
        assert!(validate_project("a--b").is_err());
    }

    pub(super) fn hex_sha(bytes: &[u8]) -> String {
        hex::encode(Sha256::digest(bytes))
    }

    pub(super) fn write_archive(files: &[(String, Vec<u8>)]) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "fx-verify-{}.tar.gz",
            uuid::Uuid::new_v4()
        ));
        let file = File::create(&path).expect("temp archive");
        let encoder = flate2::write::GzEncoder::new(file, flate2::Compression::default());
        let mut builder = tar::Builder::new(encoder);
        for (name, data) in files {
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            builder
                .append_data(&mut header, name, data.as_slice())
                .expect("append archive member");
        }
        let encoder = builder.into_inner().expect("tar trailer");
        encoder.finish().expect("gzip trailer");
        path
    }

    fn expected_map(image: &Image) -> BTreeMap<String, Image> {
        let mut map = BTreeMap::new();
        map.insert("app".to_string(), image.clone());
        map
    }

    /// Docker 25+ archive: legacy `manifest.json` plus a full OCI layout, including the
    /// attestation descriptor that must not be mistaken for a second tag.
    pub(super) fn hybrid_fixture(alias: &str) -> (Vec<(String, Vec<u8>)>, Image) {
        let config = br#"{"architecture":"amd64","os":"linux"}"#.to_vec();
        let config_digest = hex_sha(&config);
        let manifest = serde_json::to_vec(&serde_json::json!({
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": format!("sha256:{config_digest}"),
                "size": config.len(),
            },
            "layers": [],
        }))
        .unwrap();
        let manifest_digest = hex_sha(&manifest);
        let attestation = br#"{"attestation":true}"#.to_vec();
        let attestation_digest = hex_sha(&attestation);
        let index = serde_json::to_vec(&serde_json::json!({
            "schemaVersion": 2,
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": format!("sha256:{manifest_digest}"),
                    "size": manifest.len(),
                    "annotations": {"org.opencontainers.image.ref.name": alias},
                },
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": format!("sha256:{attestation_digest}"),
                    "size": attestation.len(),
                    "annotations": {
                        "org.opencontainers.image.ref.name": alias,
                        "io.containerd.manifest.subject": format!("sha256:{manifest_digest}"),
                    },
                },
            ],
        }))
        .unwrap();
        let legacy = serde_json::to_vec(&serde_json::json!([
            {
                "Config": format!("blobs/sha256/{config_digest}"),
                "RepoTags": [alias],
                "Layers": [],
            }
        ]))
        .unwrap();
        let files = vec![
            (
                "oci-layout".to_string(),
                br#"{"imageLayoutVersion":"1.0.0"}"#.to_vec(),
            ),
            ("index.json".to_string(), index),
            ("manifest.json".to_string(), legacy),
            (format!("blobs/sha256/{config_digest}"), config),
            (format!("blobs/sha256/{manifest_digest}"), manifest),
            (format!("blobs/sha256/{attestation_digest}"), attestation),
        ];
        (
            files,
            Image {
                alias: alias.to_string(),
                image_id: format!("sha256:{config_digest}"),
                manifest_digest: Some(format!("sha256:{manifest_digest}")),
            },
        )
    }

    fn legacy_fixture(alias: &str) -> (Vec<(String, Vec<u8>)>, Image) {
        let config = b"{}".to_vec();
        let config_digest = hex_sha(&config);
        let legacy = serde_json::to_vec(&serde_json::json!([
            {
                "Config": format!("{config_digest}.json"),
                "RepoTags": [alias],
                "Layers": [],
            }
        ]))
        .unwrap();
        let files = vec![
            ("manifest.json".to_string(), legacy),
            (format!("{config_digest}.json"), config),
        ];
        (
            files,
            Image {
                alias: alias.to_string(),
                image_id: format!("sha256:{config_digest}"),
                manifest_digest: None,
            },
        )
    }

    #[test]
    fn hybrid_archive_requires_and_verifies_both_digests() {
        let alias = "factorix-app:1.0.0-332fb1e";
        let (files, image) = hybrid_fixture(alias);
        let path = write_archive(&files);
        let report = verify_archive(&path, &expected_map(&image)).expect("hybrid archive");
        assert_eq!(report.format, ArchiveFormat::DockerHybrid);
        assert_eq!(report.images.len(), 1, "attestation must not add a tag");
        let observed = &report.images[alias];
        assert_eq!(observed.image_id, image.image_id);
        assert_eq!(observed.manifest_digest, image.manifest_digest);

        let mut wrong = image.clone();
        wrong.manifest_digest = Some(format!("sha256:{}", "0".repeat(64)));
        assert!(verify_archive(&path, &expected_map(&wrong)).is_err());

        let mut without_manifest = image.clone();
        without_manifest.manifest_digest = None;
        assert!(verify_archive(&path, &expected_map(&without_manifest)).is_err());
        let _ = fs::remove_file(path);
    }

    #[test]
    fn hybrid_archive_resolves_nested_multiarch_index_like_docker29() {
        let alias = "postgres:17-alpine";
        let amd_config = br#"{"os":"linux","architecture":"amd64"}"#.to_vec();
        let amd_config_digest = hex_sha(&amd_config);
        let amd_manifest = serde_json::to_vec(&serde_json::json!({
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": format!("sha256:{amd_config_digest}"),
                "size": amd_config.len(),
            },
            "layers": [],
        }))
        .unwrap();
        let amd_manifest_digest = hex_sha(&amd_manifest);

        let arm_config = br#"{"os":"linux","architecture":"arm64"}"#.to_vec();
        let arm_config_digest = hex_sha(&arm_config);
        let arm_manifest = serde_json::to_vec(&serde_json::json!({
            "schemaVersion": 2,
            "config": {"digest": format!("sha256:{arm_config_digest}"), "size": arm_config.len()},
            "layers": [],
        }))
        .unwrap();
        let arm_manifest_digest = hex_sha(&arm_manifest);

        let attestation = br#"{"attestation":true}"#.to_vec();
        let attestation_digest = hex_sha(&attestation);

        let nested = serde_json::to_vec(&serde_json::json!({
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": format!("sha256:{amd_manifest_digest}"),
                    "size": amd_manifest.len(),
                    "platform": {"architecture": "amd64", "os": "linux"},
                },
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": format!("sha256:{arm_manifest_digest}"),
                    "size": arm_manifest.len(),
                    "platform": {"architecture": "arm64", "os": "linux"},
                },
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": format!("sha256:{attestation_digest}"),
                    "size": attestation.len(),
                    "platform": {"architecture": "unknown", "os": "unknown"},
                    "annotations": {
                        "vnd.docker.reference.type": "attestation-manifest",
                        "vnd.docker.reference.digest": format!("sha256:{amd_manifest_digest}"),
                    },
                },
            ],
        }))
        .unwrap();
        let nested_digest = hex_sha(&nested);
        let index = serde_json::to_vec(&serde_json::json!({
            "schemaVersion": 2,
            "manifests": [{
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "digest": format!("sha256:{nested_digest}"),
                "size": nested.len(),
                "annotations": {"org.opencontainers.image.ref.name": "17-alpine"},
            }],
        }))
        .unwrap();
        let legacy = serde_json::to_vec(&serde_json::json!([{
            "Config": format!("blobs/sha256/{amd_config_digest}"),
            "RepoTags": [alias],
            "Layers": [],
        }]))
        .unwrap();
        let files = vec![
            (
                "oci-layout".to_string(),
                br#"{"imageLayoutVersion":"1.0.0"}"#.to_vec(),
            ),
            ("index.json".to_string(), index),
            ("manifest.json".to_string(), legacy),
            (format!("blobs/sha256/{nested_digest}"), nested),
            (format!("blobs/sha256/{amd_config_digest}"), amd_config),
            (format!("blobs/sha256/{amd_manifest_digest}"), amd_manifest),
            (format!("blobs/sha256/{arm_config_digest}"), arm_config),
            (format!("blobs/sha256/{arm_manifest_digest}"), arm_manifest),
            (format!("blobs/sha256/{attestation_digest}"), attestation),
        ];
        let image = Image {
            alias: alias.to_string(),
            image_id: format!("sha256:{amd_config_digest}"),
            manifest_digest: Some(format!("sha256:{amd_manifest_digest}")),
        };
        let path = write_archive(&files);
        let report =
            verify_archive(&path, &expected_map(&image)).expect("nested multiarch archive");
        assert_eq!(report.format, ArchiveFormat::DockerHybrid);
        assert_eq!(report.images.len(), 1);
        assert_eq!(report.images[alias].image_id, image.image_id);
        assert_eq!(report.images[alias].manifest_digest, image.manifest_digest);

        let mut wrong = image.clone();
        wrong.manifest_digest = Some(format!("sha256:{}", "e".repeat(64)));
        assert!(verify_archive(&path, &expected_map(&wrong)).is_err());
        let _ = fs::remove_file(path);
    }

    #[test]
    fn hybrid_archive_rejects_config_disagreement() {
        let alias = "factorix-app:1.0.0-332fb1e";
        let (mut files, image) = hybrid_fixture(alias);
        let other_config = br#"{"other":true}"#.to_vec();
        let other_digest = hex_sha(&other_config);
        files.push((format!("blobs/sha256/{other_digest}"), other_config));
        let legacy = files
            .iter()
            .position(|(name, _)| name == "manifest.json")
            .expect("legacy manifest");
        files[legacy].1 = serde_json::to_vec(&serde_json::json!([
            {
                "Config": format!("blobs/sha256/{other_digest}"),
                "RepoTags": [alias],
                "Layers": [],
            }
        ]))
        .unwrap();
        let path = write_archive(&files);
        assert!(verify_archive(&path, &expected_map(&image)).is_err());
        let _ = fs::remove_file(path);
    }

    #[test]
    fn legacy_archive_cannot_claim_an_unverified_oci_manifest() {
        let alias = "factorix-app:1.0.0-332fb1e";
        let (files, mut image) = legacy_fixture(alias);
        let path = write_archive(&files);
        let report = verify_archive(&path, &expected_map(&image)).expect("legacy archive");
        assert_eq!(report.format, ArchiveFormat::DockerLegacy);
        assert!(report.images[alias].manifest_digest.is_none());

        image.manifest_digest = Some(format!("sha256:{}", "d".repeat(64)));
        assert!(verify_archive(&path, &expected_map(&image)).is_err());
        let _ = fs::remove_file(path);
    }

    #[test]
    fn image_matches_only_verified_engine_ids() {
        let image = Image {
            alias: "factorix-app:1.0.0".to_string(),
            image_id: format!("sha256:{}", "a".repeat(64)),
            manifest_digest: Some(format!("sha256:{}", "b".repeat(64))),
        };
        assert!(image.matches_engine_id(&image.image_id));
        assert!(image.matches_engine_id(image.manifest_digest.as_deref().unwrap()));
        assert!(!image.matches_engine_id(&format!("sha256:{}", "c".repeat(64))));
        assert!(!image.matches_engine_id(""));

        let legacy = Image {
            alias: "factorix-app:1.0.0".to_string(),
            image_id: format!("sha256:{}", "a".repeat(64)),
            manifest_digest: None,
        };
        assert!(!legacy.matches_engine_id(&format!("sha256:{}", "b".repeat(64))));
    }

    fn manifest_value(capabilities: Option<serde_json::Value>) -> serde_json::Value {
        let keys = ["app", "postgres", "rabbitmq", "tdengine"];
        let mut images = serde_json::Map::new();
        for (index, key) in keys.iter().enumerate() {
            images.insert(
                (*key).to_string(),
                serde_json::json!({
                    "alias": format!("factorix-{key}:1.0.0"),
                    "image_id": format!(
                        "sha256:{}",
                        std::iter::repeat((b'1' + index as u8) as char).take(64).collect::<String>()
                    ),
                }),
            );
        }
        let mut value = serde_json::json!({
            "schema_version": 1,
            "version": "1.0.0",
            "source_commit": "332fb1e",
            "alembic_head": "0024_catalog_revision_allocator",
            "images": images,
        });
        if let Some(capabilities) = capabilities {
            value["capabilities"] = capabilities;
        }
        value
    }

    #[test]
    fn load_resolves_docker_alias_not_service_key() {
        let manifest: Manifest = serde_json::from_value(manifest_value(None)).unwrap();
        manifest.validate().unwrap();
        let image = manifest.image_by_alias("factorix-postgres:1.0.0").unwrap();
        assert_eq!(image.image_id, manifest.images["postgres"].image_id);
        assert!(manifest.image_by_alias("postgres").is_err());
        assert!(manifest.image_by_alias("factorix-postgres:other").is_err());
    }

    #[test]
    fn capabilities_are_nested_and_enforced() {
        let absent: Manifest = serde_json::from_value(manifest_value(None)).expect("absent capabilities");
        absent.validate().expect("absent capabilities are approved");

        let approved: Manifest = serde_json::from_value(manifest_value(Some(serde_json::json!({
            "ota": false,
            "managed_database_encryption": false
        }))))
        .expect("approved capabilities");
        approved.validate().expect("false capabilities are approved");

        let requested: Manifest = serde_json::from_value(manifest_value(Some(serde_json::json!({
            "ota": true
        }))))
        .expect("parse requested capability");
        assert!(requested.validate().is_err());

        assert!(serde_json::from_value::<Manifest>(manifest_value(Some(serde_json::json!({
            "remote_updates": true
        }))))
        .is_err());

        let mut legacy_shape = manifest_value(None);
        legacy_shape["ota"] = serde_json::json!(false);
        assert!(serde_json::from_value::<Manifest>(legacy_shape).is_err());
    }

    #[test]
    fn release_version_history_is_strict_and_absent_means_current_only() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        assert_eq!(
            allowed_data_release_versions(root, "1.0.0-beta.1").unwrap(),
            BTreeSet::from(["1.0.0-beta.1".to_string()])
        );
        crate::registry::write_json(
            &root.join(RELEASE_VERSIONS_FILE),
            &vec!["1.0.0-beta.1".to_string(), "1.0.0-beta.2".to_string()],
        )
        .unwrap();
        let allowed = allowed_data_release_versions(root, "1.0.0-beta.2").unwrap();
        assert!(allowed.contains("1.0.0-beta.1"));
        assert!(allowed.contains("1.0.0-beta.2"));
        assert!(allowed_data_release_versions(root, "1.0.0-beta.3").is_err());
        crate::registry::write_json(
            &root.join(RELEASE_VERSIONS_FILE),
            &vec!["1.0.0-beta.1 arbitrary".to_string()],
        )
        .unwrap();
        assert!(allowed_data_release_versions(root, "1.0.0-beta.1").is_err());
    }

    fn secret_mounts(root: &Path, include_update: bool) -> Vec<Value> {
        let mut mounts = Vec::new();
        for (_, name) in crate::provisioning::RUNTIME_SECRET_FILES {
            mounts.push(json!({
                "Type": "bind",
                "Source": root.join("runtime-secrets").join(name).to_string_lossy(),
                "Destination": crate::provisioning::secret_file_destination(name),
                "RW": false,
            }));
        }
        if include_update {
            mounts.push(json!({
                "Type": "bind",
                "Source": root.join("update-control").to_string_lossy(),
                "Destination": "/run/factorix-update",
                "RW": false,
            }));
            mounts.push(json!({
                "Type": "bind",
                "Source": root.join(UPDATE_SECRET_FILE).to_string_lossy(),
                "Destination": UPDATE_SECRET_DESTINATION,
                "RW": false,
            }));
        }
        mounts
    }

    fn app_secret_env(root: &Path, instance_id: &str, include_update: bool) -> Value {
        let mut env: Vec<String> = crate::provisioning::RUNTIME_SECRET_FILES
            .iter()
            .map(|(key, name)| {
                format!("{key}_FILE={}", crate::provisioning::secret_file_destination(name))
            })
            .collect();
        if include_update {
            env.push(format!("FACTORIX_UPDATE_SECRET_FILE={UPDATE_SECRET_DESTINATION}"));
            env.push(format!("FACTORIX_UPDATE_INSTANCE_ID={instance_id}"));
        }
        env.push("FACTORIX_ENVIRONMENT=production".into());
        json!({
            "Config": {"Env": env},
            "Mounts": secret_mounts(root, include_update),
        })
    }

    #[test]
    fn update_secret_mount_and_env_require_marker_and_exact_binding() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let mut mounts = secret_mounts(root, false);
        let info = app_secret_env(root, "instance-1", false);
        verify_app_secret_mounts(&mounts).unwrap();
        verify_app_secret_container(&info).unwrap();
        assert!(!update_secret_enabled(root).unwrap());
        assert_eq!(expected_app_secret_mount_count(root).unwrap(), 5);
        assert!(verify_app_secret_mounts_for(root, &mounts).is_ok());

        let marker = root.join(UPDATE_SECRET_FILE);
        fs::write(&marker, b"synthetic-update-secret").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&marker, fs::Permissions::from_mode(0o600)).unwrap();
        }
        assert!(update_secret_enabled(root).unwrap());
        assert_eq!(expected_app_secret_mount_count(root).unwrap(), 7);
        mounts = secret_mounts(root, true);
        let info = app_secret_env(root, "instance-1", true);
        verify_app_secret_mounts_for(root, &mounts).unwrap();
        verify_app_secret_container_for(root, &info, "instance-1").unwrap();
        assert!(verify_app_secret_mounts(&mounts).is_err());
        assert!(verify_app_secret_mounts_for(root, &secret_mounts(root, false)).is_err());
        let mut writeable = mounts.clone();
        let last = writeable.last_mut().unwrap();
        last["RW"] = json!(true);
        assert!(verify_app_secret_mounts_for(root, &writeable).is_err());
        let mut wrong_source = mounts.clone();
        wrong_source.last_mut().unwrap()["Source"] = json!("/tmp/other-secret");
        assert!(verify_app_secret_mounts_for(root, &wrong_source).is_err());

        let mut wrong_id = app_secret_env(root, "instance-2", true);
        assert!(verify_app_secret_container_for(root, &wrong_id, "instance-1").is_err());
        wrong_id["Config"]["Env"].as_array_mut().unwrap().push(json!("FACTORIX_UPDATE_SECRET=leak"));
        assert!(verify_app_secret_container_for(root, &wrong_id, "instance-1").is_err());
        let mut extra = app_secret_env(root, "instance-1", true);
        extra["Config"]["Env"].as_array_mut().unwrap().push(json!("FACTORIX_UPDATE_OTHER=unexpected"));
        assert!(verify_app_secret_container_for(root, &extra, "instance-1").is_err());
        let mut missing = app_secret_env(root, "instance-1", false);
        assert!(verify_app_secret_container_for(root, &missing, "instance-1").is_err());
        missing["Config"]["Env"].as_array_mut().unwrap().push(json!(format!("FACTORIX_UPDATE_SECRET_FILE={UPDATE_SECRET_DESTINATION}")));
        missing["Config"]["Env"].as_array_mut().unwrap().push(json!("FACTORIX_UPDATE_INSTANCE_ID=instance-1"));
        missing["Mounts"] = Value::Array(secret_mounts(root, true));
        assert!(verify_app_secret_container_for(root, &missing, "instance-1").is_ok());
    }
}

#[cfg(test)]
pub(crate) mod online_installer_tests {
    use super::*;
    use super::tests::{hex_sha, hybrid_fixture, write_archive};

    fn online_manifest_for(app_alias: &str) -> (Manifest, Image) {
        let (_, app) = hybrid_fixture(app_alias);
        let dep = |name: &str, c: char, m: char| Image {
            alias: format!("factorix-deps/{name}:1.0.0"),
            image_id: format!("sha256:{}", c.to_string().repeat(64)),
            manifest_digest: Some(format!("sha256:{}", m.to_string().repeat(64))),
        };
        let images = BTreeMap::from([
            ("app".to_string(), app.clone()),
            ("postgres".to_string(), dep("postgres", 'b', 'e')),
            ("rabbitmq".to_string(), dep("rabbitmq", 'c', 'f')),
            ("tdengine".to_string(), dep("tdengine", 'd', 'a')),
        ]);
        let manifest = Manifest {
            schema_version: 2,
            version: "1.0.0-demo.1".into(),
            source_commit: "0123456789abcdef0123456789abcdef01234567".into(),
            alembic_head: "0027_rbac_roles".into(),
            images,
            capabilities: Default::default(),
        };
        manifest.validate().expect("valid online manifest");
        (manifest, app)
    }

    fn temp_test_dir(label: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("fx-online-{label}-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn legacy_alias_archive(entries: &[(&str, &[u8])]) -> PathBuf {
        let mut files = vec![];
        let mut items = vec![];
        for (alias, config) in entries {
            let digest = hex_sha(config);
            files.push((format!("{digest}.json"), config.to_vec()));
            items.push(json!({
                "Config": format!("{digest}.json"),
                "RepoTags": [alias],
                "Layers": [],
            }));
        }
        files.push((
            "manifest.json".to_string(),
            serde_json::to_vec(&serde_json::Value::Array(items)).unwrap(),
        ));
        write_archive(&files)
    }

    fn write_online_root(manifest: &Manifest, archive: &Path) -> PathBuf {
        let root = temp_test_dir("pkg");
        populate_online_root(&root, manifest, archive);
        root
    }

    fn populate_online_root(root: &Path, manifest: &Manifest, archive: &Path) {
        fs::create_dir_all(root.join("deployment")).unwrap();
        fs::create_dir_all(root.join("release")).unwrap();
        fs::create_dir_all(root.join("images")).unwrap();
        fs::write(root.join("deployment/compose.yaml"), b"services: {}\n").unwrap();
        fs::write(
            root.join(MANIFEST_PATH),
            serde_json::to_vec(&manifest).unwrap(),
        )
        .unwrap();
        fs::copy(archive, root.join(ARCHIVE_PATH)).unwrap();
        let mut lines = String::new();
        for rel in [
            "deployment/compose.yaml",
            MANIFEST_PATH,
            ARCHIVE_PATH,
        ] {
            lines.push_str(&format!("{}  {rel}\n", hash(&root.join(rel)).unwrap()));
        }
        fs::write(root.join(CHECKSUMS_PATH), lines).unwrap();
    }

    pub(crate) fn recovery_media() -> Result<(tempfile::TempDir, Package)> {
        let alias = "factorix/appliance:1.1.0";
        let (mut manifest, _) = online_manifest_for(alias);
        manifest.version = "1.1.0".into();
        manifest.alembic_head = "0040_output_policy".into();
        let (files, _) = hybrid_fixture(alias);
        let archive = write_archive(&files);
        let directory = tempfile::tempdir()?;
        populate_online_root(directory.path(), &manifest, &archive);
        fs::remove_file(archive)?;
        let package = Package::open(directory.path())?;
        Ok((directory, package))
    }

    #[test]
    fn online_manifest_schema_and_archive_shape_are_strict() {
        let alias = "factorix/appliance:1.0.0-demo.1";
        let (manifest, _) = online_manifest_for(alias);
        let (files, _) = hybrid_fixture(alias);
        let archive = write_archive(&files);
        let root = write_online_root(&manifest, &archive);
        let package = Package::open(&root).expect("online app-only package opens");
        assert!(package.manifest.is_online());
        assert_eq!(package.inspect_archive().unwrap().images.len(), 1);
        let _ = fs::remove_dir_all(&root);
        let _ = fs::remove_file(&archive);

        let (files, _) = hybrid_fixture(alias);
        let archive = write_archive(&files);
        let extra = legacy_alias_archive(&[
            (alias, br#"{"app":1}"#),
            ("factorix-deps/postgres:1.0.0", br#"{"pg":1}"#),
        ]);
        let root = write_online_root(&manifest, &extra);
        assert!(Package::open(&root).is_err(), "online package rejects extra archive roles");
        let _ = fs::remove_dir_all(&root);
        let _ = fs::remove_file(&archive);
        let _ = fs::remove_file(&extra);

        let only_dep = legacy_alias_archive(&[("factorix-deps/postgres:1.0.0", br#"{"pg":1}"#)]);
        assert!(verify_archive(&only_dep, &manifest.archive_images().unwrap()).is_err());
        let _ = fs::remove_file(&only_dep);

        let mut value = serde_json::to_value(&manifest).unwrap();
        value["schema_version"] = json!(3);
        let invalid: Manifest = serde_json::from_value(value.clone()).unwrap();
        assert!(invalid.validate().is_err());
        value["schema_version"] = json!(2);
        value["images"]["postgres"].as_object_mut().unwrap().remove("manifest_digest");
        let missing: Manifest = serde_json::from_value(value).unwrap();
        assert!(missing.validate().is_err());
    }

    struct OnlineDocker {
        daemon_id: String,
        aliases: std::sync::Mutex<BTreeMap<String, String>>,
        available: std::sync::Mutex<BTreeMap<String, Value>>,
        pull_populates: std::sync::Mutex<BTreeMap<String, Value>>,
        pull_fail: std::sync::atomic::AtomicBool,
        calls: std::sync::Mutex<Vec<Vec<String>>>,
        app_alias: String,
        app_id: String,
    }

    impl OnlineDocker {
        fn new(app_alias: &str, app_id: &str) -> Self {
            Self {
                daemon_id: "daemon-fixture".into(),
                aliases: std::sync::Mutex::new(BTreeMap::new()),
                available: std::sync::Mutex::new(BTreeMap::new()),
                pull_populates: std::sync::Mutex::new(BTreeMap::new()),
                pull_fail: std::sync::atomic::AtomicBool::new(false),
                calls: std::sync::Mutex::new(vec![]),
                app_alias: app_alias.into(),
                app_id: app_id.into(),
            }
        }
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
        fn mutating_calls(&self) -> Vec<Vec<String>> {
            self.calls()
                .into_iter()
                .filter(|a| {
                    a.first().map(String::as_str) == Some("load")
                        || (a.first().map(String::as_str) == Some("image")
                            && matches!(a.get(1).map(String::as_str), Some("tag" | "pull")))
                })
                .collect()
        }
        fn image(service: &Manifest, name: &str) -> Image {
            service.images[name].clone()
        }
    }

    impl crate::docker::DockerRunner for OnlineDocker {
        fn invoke(
            &self,
            args: &[OsString],
            input: Option<&[u8]>,
            _: Duration,
        ) -> Result<crate::docker::Output> {
            assert!(input.is_none());
            use crate::docker::Output;
            let args: Vec<String> = args.iter().map(|a| a.to_string_lossy().into_owned()).collect();
            self.calls.lock().unwrap().push(args.clone());
            let ok = |stdout: Vec<u8>| Ok(Output { success: true, stdout });
            let fail = || Ok(Output { success: false, stdout: vec![] });
            match args.first().map(String::as_str) {
                Some("info") => {
                    if args == ["info", "--format", "{{.ID}}"] {
                        ok(format!("{}\n", self.daemon_id).into_bytes())
                    } else {
                        fail()
                    }
                }
                Some("image") => match args.get(1).map(String::as_str) {
                    Some("ls") => {
                        let filter = args
                            .iter()
                            .filter_map(|a| a.strip_prefix("reference="))
                            .next()
                            .unwrap_or("");
                        let out = self
                            .aliases
                            .lock()
                            .unwrap()
                            .get(filter)
                            .map(|id| format!("{filter} {id}\n"))
                            .unwrap_or_default();
                        ok(out.into_bytes())
                    }
                    Some("inspect") => {
                        let reference = args.last().unwrap();
                        let mut found = self.available.lock().unwrap().get(reference).cloned();
                        if found.is_none() {
                            if let Some(id) = self.aliases.lock().unwrap().get(reference) {
                                found = Some(json!({"Id": id, "Os": "linux", "Architecture": "amd64"}));
                            }
                        }
                        match found {
                            Some(value) => ok(serde_json::to_vec(&value).unwrap()),
                            None => fail(),
                        }
                    }
                    Some("pull") => {
                        assert_eq!(args.get(2).map(String::as_str), Some("--platform"));
                        assert_eq!(args.get(3).map(String::as_str), Some("linux/amd64"));
                        if self.pull_fail.load(std::sync::atomic::Ordering::SeqCst) {
                            return fail();
                        }
                        let reference = args.last().unwrap();
                        if let Some(value) = self.pull_populates.lock().unwrap().get(reference).cloned() {
                            self.available
                                .lock()
                                .unwrap()
                                .insert(reference.clone(), value);
                            ok(vec![])
                        } else {
                            fail()
                        }
                    }
                    Some("tag") => {
                        assert_eq!(args.len(), 4);
                        let source = &args[2];
                        let alias = &args[3];
                        let id = {
                            let available = self.available.lock().unwrap();
                            if let Some(value) = available.get(source) {
                                value["Id"].as_str().map(str::to_string)
                            } else {
                                available
                                    .values()
                                    .find(|value| value["Id"] == json!(source))
                                    .and_then(|value| value["Id"].as_str().map(str::to_string))
                            }
                        };
                        if let Some(id) = id {
                            self.aliases.lock().unwrap().insert(alias.clone(), id);
                            ok(vec![])
                        } else {
                            fail()
                        }
                    }
                    _ => fail(),
                },
                Some("load") => {
                    assert!(args.iter().any(|a| a == "--input"));
                    self.aliases
                        .lock()
                        .unwrap()
                        .insert(self.app_alias.clone(), self.app_id.clone());
                    ok(vec![])
                }
                _ => fail(),
            }
        }
    }

    fn make_online_package() -> (PathBuf, Package, Manifest) {
        let dir = temp_test_dir("load");
        let alias = "factorix/appliance:1.0.0-demo.1";
        let (manifest, _) = online_manifest_for(alias);
        let (files, _) = hybrid_fixture(alias);
        let archive = write_archive(&files);
        let archive_checksum = hash(&archive).unwrap();
        let package = Package {
            root: dir.clone(),
            manifest: manifest.clone(),
            archive,
            files: BTreeMap::from([(ARCHIVE_PATH.to_string(), archive_checksum)]),
        };
        (dir, package, manifest)
    }

    fn linux_image(id: &str) -> Value {
        json!({"Id": id, "Os": "linux", "Architecture": "amd64"})
    }

    fn populate_official_pulls(fake: &OnlineDocker, manifest: &Manifest) {
        for (service, repo) in [
            ("tdengine", "docker.io/tdengine/tsdb"),
            ("postgres", "docker.io/library/postgres"),
            ("rabbitmq", "docker.io/library/rabbitmq"),
        ] {
            let image = OnlineDocker::image(manifest, service);
            fake.pull_populates.lock().unwrap().insert(
                format!("{repo}@{}", image.manifest_digest.clone().unwrap()),
                linux_image(&image.manifest_digest.clone().unwrap()),
            );
        }
    }

    #[test]
    fn online_load_retries_tdengine_once_then_stops_before_provisioning() {
        let (dir, package, manifest) = make_online_package();
        let app = OnlineDocker::image(&manifest, "app");
        let app_id = app.manifest_digest.clone().unwrap();
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        populate_official_pulls(&fake, &manifest);
        fake.pull_fail.store(true, std::sync::atomic::Ordering::SeqCst);
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        let err = package.load(&docker).unwrap_err().to_string();
        assert!(err.contains("Could not download pinned official image for tdengine"), "{err}");
        let td_ref = format!("docker.io/tdengine/tsdb@{}", manifest.images["tdengine"].manifest_digest.clone().unwrap());
        assert_eq!(fake.mutating_calls(), vec![vec![
            "image".into(), "pull".into(), "--platform".into(), "linux/amd64".into(), td_ref,
        ]; 2]);
        assert!(!fake.calls().iter().any(|a| a.iter().any(|x| x.starts_with("docker.io/library/postgres@") || x.starts_with("docker.io/library/rabbitmq@"))));
        let _ = fs::remove_file(&package.archive);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn online_load_rejects_wrong_tdengine_pull_identity_without_later_actions() {
        let (dir, package, manifest) = make_online_package();
        let app = OnlineDocker::image(&manifest, "app");
        let app_id = app.manifest_digest.clone().unwrap();
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        populate_official_pulls(&fake, &manifest);
        let td_ref = format!("docker.io/tdengine/tsdb@{}", manifest.images["tdengine"].manifest_digest.clone().unwrap());
        let wrong = format!("sha256:{}", "8".repeat(64));
        fake.pull_populates.lock().unwrap().insert(td_ref.clone(), linux_image(&wrong));
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        let err = package.load(&docker).unwrap_err().to_string();
        assert!(err.contains("does not match the pinned release identity"), "{err}");
        assert_eq!(fake.mutating_calls(), vec![vec![
            "image".into(), "pull".into(), "--platform".into(), "linux/amd64".into(), td_ref,
        ]]);
        assert!(!fake.calls().iter().any(|a| a.iter().any(|x| x.starts_with("docker.io/library/postgres@") || x.starts_with("docker.io/library/rabbitmq@"))));
        let _ = fs::remove_file(&package.archive);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn online_load_pulls_exact_official_dependencies_before_app_only_load() {
        let (dir, package, manifest) = make_online_package();
        let app = OnlineDocker::image(&manifest, "app");
        let app_id = app.manifest_digest.clone().unwrap();
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        populate_official_pulls(&fake, &manifest);
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        package.load(&docker).expect("online load");
        let mut expected = Vec::new();
        for (service, repo) in [
            ("tdengine", "docker.io/tdengine/tsdb"),
            ("postgres", "docker.io/library/postgres"),
            ("rabbitmq", "docker.io/library/rabbitmq"),
        ] {
            let image = OnlineDocker::image(&manifest, service);
            let reference = format!("{repo}@{}", image.manifest_digest.clone().unwrap());
            expected.push(vec![
                "image".into(), "pull".into(), "--platform".into(), "linux/amd64".into(), reference.clone(),
            ]);
            expected.push(vec!["image".into(), "tag".into(), reference, image.alias.clone()]);
        }
        expected.push(vec!["load".into(), "--input".into(), package.archive.to_string_lossy().into_owned()]);
        assert_eq!(fake.mutating_calls(), expected);
        for image in manifest.images.values() {
            assert!(fake.aliases.lock().unwrap().contains_key(&image.alias));
        }
        let _ = fs::remove_file(&package.archive);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn online_load_reuses_verified_cache_without_pull_or_tag() {
        let (dir, package, manifest) = make_online_package();
        let app = OnlineDocker::image(&manifest, "app");
        let app_id = app.manifest_digest.clone().unwrap();
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        for image in manifest.images.values() {
            let id = image.manifest_digest.clone().unwrap();
            if image.alias != app.alias {
                fake.aliases.lock().unwrap().insert(image.alias.clone(), id.clone());
                fake.available.lock().unwrap().insert(image.alias.clone(), linux_image(&id));
            }
        }
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        package.load(&docker).unwrap();
        assert_eq!(fake.mutating_calls().len(), 1);
        assert_eq!(fake.mutating_calls()[0][0], "load");
        let probe = package.local_online_probe_postgres(&docker).unwrap();
        assert_eq!(probe.as_deref(), Some(manifest.images["postgres"].alias.as_str()));
        assert_eq!(fake.mutating_calls().len(), 1, "probe never pulls, tags or loads");
        let _ = fs::remove_file(&package.archive);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn online_load_rejects_conflicts_wrong_platform_daemon_and_retries_after_pull_failure() {
        let (dir, package, manifest) = make_online_package();
        let app = OnlineDocker::image(&manifest, "app");
        let app_id = app.manifest_digest.clone().unwrap();
        let pg = OnlineDocker::image(&manifest, "postgres");
        let rmq = OnlineDocker::image(&manifest, "rabbitmq");

        // A conflicting existing alias fails before any pull.
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        let other = format!("sha256:{}", "9".repeat(64));
        fake.aliases.lock().unwrap().insert(pg.alias.clone(), other.clone());
        fake.available.lock().unwrap().insert(pg.alias.clone(), linux_image(&other));
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        assert!(package.load(&docker).unwrap_err().to_string().contains("Refusing to replace"));
        assert!(fake.mutating_calls().is_empty());

        // Correct ID but wrong platform on an existing alias is rejected before pull.
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        let pg_id = pg.manifest_digest.clone().unwrap();
        fake.aliases.lock().unwrap().insert(pg.alias.clone(), pg_id.clone());
        fake.available.lock().unwrap().insert(
            pg.alias.clone(),
            json!({"Id": pg_id, "Os": "windows", "Architecture": "amd64"}),
        );
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        assert!(package.load(&docker).unwrap_err().to_string().contains("not linux/amd64"));
        assert!(fake.mutating_calls().is_empty());

        // Daemon rebound fails before mutation.
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        let moved = fake.clone_state_with_daemon("other-daemon");
        moved.available.lock().unwrap().insert(rmq.alias.clone(), linux_image(&rmq.manifest_digest.clone().unwrap()));
        let docker = Docker::with_mock("daemon-fixture", moved.clone());
        assert!(package.load(&docker).unwrap_err().to_string().contains("daemon identity changed"));
        assert!(moved.mutating_calls().is_empty());

        // First official pull fails before any tag/load; retry succeeds with the same package.
        let fake = std::sync::Arc::new(OnlineDocker::new(&app.alias, &app_id));
        populate_official_pulls(&fake, &manifest);
        fake.pull_fail.store(true, std::sync::atomic::Ordering::SeqCst);
        let docker = Docker::with_mock("daemon-fixture", fake.clone());
        assert!(package.load(&docker).is_err());
        assert!(!fake.calls().iter().any(|a| a.first() == Some(&"load".to_string())));
        fake.pull_fail.store(false, std::sync::atomic::Ordering::SeqCst);
        package.load(&docker).expect("retry succeeds after network restored");
        assert_eq!(fake.calls().iter().filter(|a| a.first() == Some(&"load".to_string())).count(), 1);
        let _ = fs::remove_file(&package.archive);
        let _ = fs::remove_dir_all(&dir);
    }

    impl OnlineDocker {
        fn clone_state_with_daemon(self: &std::sync::Arc<Self>, daemon: &str) -> std::sync::Arc<Self> {
            std::sync::Arc::new(Self {
                daemon_id: daemon.into(),
                aliases: std::sync::Mutex::new(self.aliases.lock().unwrap().clone()),
                available: std::sync::Mutex::new(self.available.lock().unwrap().clone()),
                pull_populates: std::sync::Mutex::new(self.pull_populates.lock().unwrap().clone()),
                pull_fail: std::sync::atomic::AtomicBool::new(false),
                calls: std::sync::Mutex::new(vec![]),
                app_alias: self.app_alias.clone(),
                app_id: self.app_id.clone(),
            })
        }
    }
}

#[cfg(test)]
mod runtime_secret_contract_tests {
    use super::*;
    use crate::provisioning::{secret_file_destination, RUNTIME_SECRET_FILES};

    fn synthetic_container() -> Value {
        let mut env = vec![
            json!("FACTORIX_SECURITY_PROFILE=managed"),
            json!("FACTORIX_SCHEMA_MODE=verify"),
        ];
        for (key, name) in RUNTIME_SECRET_FILES {
            env.push(json!(format!("{key}_FILE={}", secret_file_destination(name))));
        }
        let mounts: Vec<Value> = RUNTIME_SECRET_FILES
            .iter()
            .map(|(_, name)| {
                json!({
                    "Type": "bind",
                    "Source": format!("/synthetic/runtime-secrets/{name}"),
                    "Destination": secret_file_destination(name),
                    "RW": false
                })
            })
            .chain(std::iter::once(json!({
                "Type": "volume",
                "Name": "synthetic-app-data",
                "Destination": "/data",
                "RW": true
            })))
            .collect();
        json!({"Config": {"Env": env}, "Mounts": mounts})
    }

    #[test]
    fn app_secret_files_accept_exact_read_only_mounts_and_file_env() {
        verify_app_secret_container(&synthetic_container()).unwrap();
    }

    #[test]
    fn app_secret_files_reject_direct_credentials_writable_or_missing_mounts() {
        let mut direct = synthetic_container();
        direct["Config"]["Env"]
            .as_array_mut()
            .unwrap()
            .push(json!("POSTGRES_APP_PASSWORD=leak"));
        assert!(verify_app_secret_container(&direct).is_err());

        let mut wrong_path = synthetic_container();
        wrong_path["Config"]["Env"][3] = json!("FACTORIX_DATABASE_URL_FILE=/tmp/wrong");
        assert!(verify_app_secret_container(&wrong_path).is_err());

        let mut writable = synthetic_container();
        writable["Mounts"][0]["RW"] = json!(true);
        assert!(verify_app_secret_container(&writable).is_err());

        let mut duplicated = synthetic_container();
        let dup = duplicated["Mounts"][0].clone();
        duplicated["Mounts"].as_array_mut().unwrap().push(dup);
        assert!(verify_app_secret_container(&duplicated).is_err());

        let mut missing = synthetic_container();
        missing["Mounts"].as_array_mut().unwrap().remove(4);
        assert!(verify_app_secret_container(&missing).is_err());

        let mut extra_bind = synthetic_container();
        extra_bind["Mounts"].as_array_mut().unwrap().push(json!({
            "Type": "bind", "Source": "/tmp/x", "Destination": "/tmp/other", "RW": false
        }));
        assert!(verify_app_secret_container(&extra_bind).is_err());

        for forbidden_key in [
            "POSTGRES_APP_PASSWORD_FILE",
            "FACTORIX_MIGRATION_DATABASE_URL_FILE",
            "FACTORIX_DB_APP_PASSWORD",
            "FACTORIX_ADMIN_DATABASE_URL_FILE",
            "FACTORIX_DATABASE_PASSWORD",
            "FACTORIX_RABBITMQ_PASSWORD",
        ] {
            let mut bad = synthetic_container();
            bad["Config"]["Env"]
                .as_array_mut()
                .unwrap()
                .push(json!(format!("{forbidden_key}=fixture")));
            assert!(verify_app_secret_container(&bad).is_err(), "{forbidden_key}");
        }

        let mut unexpected_file = synthetic_container();
        unexpected_file["Config"]["Env"]
            .as_array_mut()
            .unwrap()
            .push(json!("FACTORIX_SMTP_PASSWORD_FILE=/run/secrets/smtp"));
        assert!(verify_app_secret_container(&unexpected_file).is_err());

        let mut wrong_source = synthetic_container();
        wrong_source["Mounts"][0]["Source"] = json!("/tmp/not-the-managed-dir/database-url");
        assert!(verify_app_secret_container(&wrong_source).is_err());
        let mut windows_source = synthetic_container();
        windows_source["Mounts"][0]["Source"] =
            json!("C:\\ProgramData\\FactoriX\\instances\\id\\runtime-secrets\\database-url");
        verify_app_secret_container(&windows_source).unwrap();
    }
}
