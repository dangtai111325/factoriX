use crate::{configuration::Plan, registry};
use anyhow::{ensure, Result};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, path::Path};
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Journal {
    pub schema_version: u32,
    pub operation_id: Uuid,
    pub deployment_id: Uuid,
    pub daemon_id: String,
    pub plan_hash: String,
    pub kind: String,
    pub stage: String,
    pub state: String,
    pub completed_steps: Vec<String>,
    pub intended_resources: BTreeMap<String, String>,
    pub owned_resources: BTreeMap<String, String>,
    pub updated_at: DateTime<Utc>,
}
impl Journal {
    pub fn new(plan: &Plan, kind: &str) -> Result<Self> {
        Ok(Self {
            schema_version: 1,
            operation_id: Uuid::new_v4(),
            deployment_id: plan.id,
            daemon_id: plan.daemon_id.clone(),
            plan_hash: plan.fingerprint()?,
            kind: kind.into(),
            stage: "Confirmed".into(),
            state: "IN_PROGRESS".into(),
            completed_steps: vec![],
            intended_resources: BTreeMap::new(),
            owned_resources: BTreeMap::new(),
            updated_at: Utc::now(),
        })
    }
    pub fn read(dir: &Path, plan: &Plan) -> Result<Self> {
        let j: Self = registry::read_json(&dir.join("journal.json"))?;
        ensure!(
            j.schema_version == 1
                && j.deployment_id == plan.id
                && j.daemon_id == plan.daemon_id
                && j.plan_hash == plan.fingerprint()?,
            "Journal does not match the installation plan"
        );
        Ok(j)
    }
    pub fn save(&mut self, dir: &Path) -> Result<()> {
        self.updated_at = Utc::now();
        registry::write_json(&dir.join("journal.json"), self)
    }
    pub fn begin_attempt(&mut self, dir: &Path) -> Result<()> {
        if self.state == "FAILED" {
            // Enter the new attempt without treating the interrupted stage as completed.
            self.stage = "Confirmed".into();
        }
        self.state = "IN_PROGRESS".into();
        self.save(dir)
    }
    pub fn stage(&mut self, dir: &Path, stage: &str) -> Result<()> {
        if !self.completed_steps.contains(&self.stage) {
            self.completed_steps.push(self.stage.clone());
        }
        self.stage = stage.into();
        self.save(dir)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::configuration::Settings;
    #[test]
    fn rejects_a_journal_for_a_different_plan() -> Result<()> {
        let dir = std::env::temp_dir().join(format!("factorix-journal-{}", Uuid::new_v4()));
        std::fs::create_dir(&dir)?;
        let run = (|| -> Result<()> {
            let id = Uuid::new_v4();
            let mut plan = Plan {
                id,
                project: format!("factorix-{}", id.simple()),
                settings: Settings::default(),
                http_bind: "127.0.0.1".into(),
                https_bind: "127.0.0.1".into(),
                http_port: 8080,
                https_port: 8443,
                url: "http://127.0.0.1:8080".into(),
                subnet: "172.26.1.0/24".parse()?,
                daemon_id: "fixture".into(),
                package_sha256: "fixture".into(),
            };
            let mut j = Journal::new(&plan, "install")?;
            j.save(&dir)?;
            j.stage(&dir, "Provisioning")?;
            assert_eq!(Journal::read(&dir, &plan)?.completed_steps, ["Confirmed"]);
            j.stage(&dir, "VerifyingDatabaseRuntime")?;
            j.state = "FAILED".into();
            j.save(&dir)?;
            let mut j = Journal::read(&dir, &plan)?;
            j.begin_attempt(&dir)?;
            j.stage(&dir, "ImportingImages")?;
            let resumed = Journal::read(&dir, &plan)?;
            assert_eq!(resumed.state, "IN_PROGRESS");
            assert_eq!(resumed.stage, "ImportingImages");
            assert_eq!(resumed.completed_steps, ["Confirmed", "Provisioning"]);
            plan.http_port = 8081;
            assert!(Journal::read(&dir, &plan).is_err());
            Ok(())
        })();
        std::fs::remove_dir_all(&dir)?;
        run
    }
}
