//! Shared Mapping v1 的协商、操作形状和资源上限。这里不持有宿主资源。
use crate::framing::{Fault, Meta, Result};
use ciborium::Value;
use serde::Deserialize;
use std::{
    collections::{BTreeMap, HashSet},
    env,
};

pub const BACKEND: &str = "linux-memfd";
pub const WINDOW: u64 = 4 << 20;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Offer {
    role: String,
    versions: Vec<u64>,
    backends: Vec<String>,
    #[serde(default)]
    actions: BTreeMap<String, Vec<String>>,
}

pub type Actions = BTreeMap<String, HashSet<String>>;

fn unique<T: Eq + std::hash::Hash>(values: &[T]) -> bool {
    values.iter().collect::<HashSet<_>>().len() == values.len()
}

fn negotiate(value: &Value, role: &str) -> Option<(bool, Actions)> {
    let offer: Offer = value.deserialized().ok()?;
    if value.as_map()?.len() != if role == "reader" { 3 } else { 4 }
        || offer.role != role
        || offer.versions.is_empty()
        || offer.versions.contains(&0)
        || !unique(&offer.versions)
        || !unique(&offer.backends)
        || offer.backends.iter().any(String::is_empty)
        || (role == "producer" && offer.actions.is_empty())
    {
        return None;
    }
    let mut actions = Actions::new();
    for (scheme, names) in offer.actions {
        if names.is_empty() || !unique(&names) {
            return None;
        }
        actions.insert(scheme, names.into_iter().collect());
    }
    Some((
        offer.versions.contains(&1) && offer.backends.iter().any(|b| b == BACKEND),
        actions,
    ))
}

pub fn reader(meta: &Meta) -> Result<bool> {
    let Some(value) = meta.get("shared_mapping") else {
        return Ok(false);
    };
    negotiate(value, "reader")
        .map(|v| v.0)
        .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))
}

pub fn producer(
    meta: &Meta,
    schemes: &BTreeMap<String, (String, HashSet<String>)>,
) -> Result<Actions> {
    let Some(value) = meta.get("shared_mapping") else {
        return Ok(Actions::new());
    };
    let mismatch = || Fault::new("CONTRACT_MISMATCH");
    let (supported, actions) = negotiate(value, "producer").ok_or_else(mismatch)?;
    for (scheme, offered) in &actions {
        if !offered.is_subset(&schemes.get(scheme).ok_or_else(mismatch)?.1) {
            return Err(mismatch());
        }
    }
    Ok(if supported { actions } else { Actions::new() })
}

pub fn operation(meta: &Meta, payload: &Value) -> Result<&'static str> {
    let invalid = || Fault::new("INVALID_ARGUMENT");
    let name = meta
        .get("operation")
        .and_then(Value::as_text)
        .ok_or_else(invalid)?;
    let (op, required, optional): (&str, &[&str], &[&str]) = match name {
        "policy_status" => ("policy_status", &["admin_cap"], &[]),
        "policy_configure" => (
            "policy_configure",
            &["admin_cap", "mode"],
            &["drain_timeout_ms"],
        ),
        "create" => (
            "create",
            &["handle", "action", "capacity", "mapping_mode"],
            &["deadline", "version", "offset"],
        ),
        "next" => ("next", &["transfer"], &["deadline"]),
        "close_transfer" => ("close_transfer", &["transfer"], &[]),
        "cancel" => ("cancel", &["request_id"], &[]),
        "confirm" => ("confirm", &["reference"], &[]),
        "release" => ("release", &["reference"], &[]),
        "query" => ("query", &["reference"], &[]),
        "rpc_result" | "rpc_reserve" | "rpc_commit" | "rpc_query" => {
            return Err(Fault::new("NOT_SUPPORTED"));
        }
        _ => return Err(invalid()),
    };
    let version = meta
        .get("protocol_version")
        .and_then(Value::as_integer)
        .ok_or_else(invalid)?;
    if meta.get("op").and_then(Value::as_text) != Some("shared_mapping")
        || (op != "create" && !matches!(payload, Value::Null))
        || required.iter().any(|key| !meta.contains_key(*key))
        || meta.keys().any(|key| {
            !["op", "operation", "protocol_version"].contains(&key.as_str())
                && !required.contains(&key.as_str())
                && !optional.contains(&key.as_str())
        })
    {
        return Err(invalid());
    }
    if version != 1.into() {
        return Err(Fault::new("NOT_SUPPORTED"));
    }
    Ok(op)
}

#[derive(Debug)]
pub struct Limits {
    pub bytes: u64,
    pub session_bytes: u64,
    pub producer_bytes: u64,
    pub receiver_bytes: u64,
    pub objects: u64,
    pub session_objects: u64,
    pub domain_objects: u64,
    pub snapshot: u64,
    pub window: u64,
    pub waiters: u64,
    pub establish_ms: u64,
    pub produce_seconds: Option<u64>,
    pub drain_ms: u64,
}

impl Limits {
    pub fn load(bounded: bool) -> Result<Self> {
        let limit = |key: &str, default: u64| -> Result<u64> {
            let name = format!("GHRAH_MAPPING_{key}");
            match env::var(&name) {
                Err(env::VarError::NotPresent) => Ok(default),
                value => value
                    .ok()
                    .and_then(|v| v.parse::<u64>().ok())
                    .filter(|v| {
                        if key == "DRAIN_MS" {
                            *v <= 5000
                        } else {
                            *v > 0 && *v <= isize::MAX as u64
                        }
                    })
                    .ok_or_else(|| Fault {
                        code: "INVALID_ARGUMENT".into(),
                        message: format!("{name} 超出有效范围"),
                    }),
            }
        };
        let max = isize::MAX as u64;
        let bytes = limit("BYTES", if bounded { 256 << 20 } else { max })?;
        let session_bytes = limit("SESSION_BYTES", if bounded { 128 << 20 } else { max })?;
        let producer_bytes = if bounded {
            limit("PRODUCER_BYTES", 128 << 20)?
        } else {
            max
        };
        let receiver_bytes = if bounded {
            limit("RECEIVER_BYTES", 128 << 20)?
        } else {
            max
        };
        let ceiling = bytes
            .min(session_bytes)
            .min(producer_bytes)
            .min(receiver_bytes);
        Ok(Self {
            bytes,
            session_bytes,
            producer_bytes,
            receiver_bytes,
            objects: limit("OBJECTS", 16)?,
            session_objects: limit("SESSION_OBJECTS", 8)?,
            domain_objects: if bounded {
                limit("DOMAIN_OBJECTS", 8)?
            } else {
                max
            },
            snapshot: if bounded {
                limit("SNAPSHOT_BYTES", 64 << 20)?.min(ceiling)
            } else {
                ceiling
            },
            window: limit("WINDOW_BYTES", WINDOW)?.min(ceiling),
            waiters: limit("WAITERS", 64)?,
            establish_ms: if bounded {
                limit("ESTABLISH_MS", 5000)?
            } else {
                max
            },
            produce_seconds: env::var_os("GHRAH_MAPPING_PRODUCE_SECONDS")
                .map(|_| limit("PRODUCE_SECONDS", 0))
                .transpose()?,
            drain_ms: limit("DRAIN_MS", 1000)?,
        })
    }
}

#[derive(Default)]
pub struct Usage {
    count: u64,
    bytes: u64,
}
impl Usage {
    pub fn add(&mut self, size: u64) {
        self.count += 1;
        self.bytes += size;
    }
    pub fn fits(&self, size: u64, objects: u64, bytes: u64) -> bool {
        self.count < objects && size <= bytes.saturating_sub(self.bytes)
    }
}
