use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Binding {
    pub principal: String,
    pub resolution_scope: Option<String>,
    #[serde(default)]
    pub diagnostics: bool,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Launch {
    pub key: String,
    pub kind: String,
    pub module: Option<String>,
    pub executable: String,
    pub binding: Binding,
    #[serde(default)]
    pub arguments: Vec<String>,
    #[serde(default = "normal")]
    pub variant: String,
    #[serde(default)]
    pub environment: Vec<(String, String)>,
    #[serde(default = "empty")]
    pub configuration: String,
}

fn normal() -> String {
    "normal".into()
}
fn empty() -> String {
    "{}".into()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Host {
    pub callers: HashMap<String, Binding>,
    pub identities: Value,
    pub launches: Vec<Launch>,
}

impl Host {
    pub fn validate(&mut self) -> Result<(), &'static str> {
        let mut subjects = HashSet::new();
        for subject in self.identities["subjects"].as_array().ok_or("subjects")? {
            let issuer = subject["issuer"]
                .as_str()
                .filter(|x| !x.is_empty())
                .ok_or("issuer")?;
            let id = subject["subject_id"]
                .as_str()
                .filter(|x| !x.is_empty())
                .ok_or("subject id")?;
            if !matches!(subject["kind"].as_str(), Some("user" | "service" | "agent"))
                || !subjects.insert(serde_json::to_string(&[issuer, id]).unwrap())
            {
                return Err("subject");
            }
        }
        let scopes = self.identities["scopes"].as_array().ok_or("scopes")?;
        let check = |record: &Binding| {
            subjects.contains(&record.principal)
                && record.resolution_scope.as_ref().is_none_or(|id| {
                    id != "root"
                        && scopes.iter().any(|scope| {
                            scope["scope_id"].as_str() == Some(id)
                                && scope["subjects"].as_array().is_some_and(|subjects| {
                                    subjects
                                        .iter()
                                        .any(|entry| entry.as_str() == Some(&record.principal))
                                })
                        })
                })
        };
        if !self.callers.contains_key("control")
            || self
                .callers
                .keys()
                .any(|name| !matches!(name.as_str(), "control" | "observer" | "peer"))
            || self.callers.values().any(|binding| !check(binding))
        {
            return Err("caller");
        }
        let mut keys = HashSet::new();
        for launch in &mut self.launches {
            let mut variables = HashSet::new();
            if launch.environment.iter().any(|(name, value)| {
                name.is_empty()
                    || name.contains(['=', '\0'])
                    || value.contains('\0')
                    || !variables.insert(name)
            }) {
                return Err("launch environment");
            }
            if launch.module.as_deref().is_some_and(|module| {
                module.split('.').any(|part| {
                    let mut chars = part.chars();
                    !chars
                        .next()
                        .is_some_and(|c| c == '_' || c.is_ascii_alphabetic())
                        || !chars.all(|c| c == '_' || c.is_alphanumeric())
                })
            }) {
                return Err("launch module");
            }
            if !check(&launch.binding)
                || !launch.executable.starts_with('/')
                || launch.key.is_empty()
                || launch.kind.is_empty()
                || launch.variant.is_empty()
                || !keys.insert((launch.key.clone(), launch.variant.clone()))
                || launch.executable.contains('\0')
            {
                return Err("launch entry");
            }
            if launch.arguments.iter().any(|arg| {
                matches!(
                    arg.split('=').next(),
                    Some(
                        "--provider-fd"
                            | "--caller-fd"
                            | "--credential"
                            | "--enrollment"
                            | "--config-json"
                            | "--windows-bootstrap"
                    )
                ) || arg.contains('\0')
            }) {
                return Err("reserved launch arguments");
            }
            let mut value: Value =
                serde_json::from_str(&launch.configuration).map_err(|_| "launch config JSON")?;
            let config = value.as_object_mut().ok_or("launch config object")?;
            if config
                .get("identities")
                .is_some_and(|snapshot| snapshot != &self.identities)
            {
                return Err("identity snapshot");
            }
            if launch.module.as_deref() == Some("ghrah_kernel.integration.entry")
                && (config.get("administrator").and_then(Value::as_str)
                    != Some(&self.callers["control"].principal)
                    || config.get("provider").and_then(Value::as_str) != Some("namespace"))
            {
                return Err("unimplemented built-in service configuration");
            }
            config.insert("identities".into(), self.identities.clone());
            launch.configuration =
                serde_json::to_string(&value).map_err(|_| "launch config encoding")?;
            if launch.configuration.len() > 65_536 {
                return Err("launch config length");
            }
        }
        Ok(())
    }
}
