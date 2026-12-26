use std::{collections::BTreeMap, rc::Rc, time::Duration};

use ciborium::Value;
use serde_json::json;
use tokio::sync::Mutex;

use super::{
    state::{Handle, Kernel, Object, Scheme, Session, TransferPolicy, monotonic, string_list},
    wire::{Fault, Meta, Result, cb, field, keys, number, text},
};

const CONTROL_BUDGET: Option<Duration> = Some(Duration::from_secs(2));

pub fn context(
    session: &Session,
    scheme: &Scheme,
    target: &str,
    invocation: Option<(&str, Option<f64>)>,
) -> Value {
    cb(json!({
        "principal": session.binding.principal, "session_id": session.id,
        "caller_domain_id": session.domain, "resolution_scope": session.binding.resolution_scope,
        "scheme_id": scheme.id, "provider_object_id": target,
        "invocation_id": invocation.map(|value| value.0),
        "deadline": invocation.and_then(|value| value.1),
    }))
}

impl TransferPolicy {
    fn parse(value: &Value) -> Result<Self> {
        let fields: Meta = value
            .deserialized()
            .map_err(|_| Fault::new("INVALID_ARGUMENT"))?;
        let kind = text(&fields, "kind")?.to_owned();
        let principals = fields
            .get("principals")
            .map(string_list)
            .transpose()?
            .unwrap_or_default();
        Ok(Self { kind, principals })
    }
}

impl Kernel {
    pub async fn register(&self, session: &Session, meta: &Meta) -> Result<Meta> {
        if !session.bootstrap {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        let guard = self.0.borrow().registering.clone();
        let _registration = guard.lock().await;
        let domain = self.domain(text(meta, "domain")?)?;
        let registration = text(meta, "registration_key")?;
        let specs = field(meta, "schemes");
        let requested = scheme_specs(specs)?;
        if domain.reaped.get() || matches!(domain.state.get(), "failed" | "stopped") {
            return Err(Fault::new("DOMAIN_RETIRED"));
        }
        if let Some((old_key, old_specs, result)) = &*domain.registered.borrow() {
            if old_key == registration && old_specs == specs {
                return Ok(result.clone());
            }
            return Err(Fault::new("REGISTRATION_CONFLICT"));
        }
        let described = domain
            .peer
            .request(
                keys(&[
                    ("op", cb("describe")),
                    ("enrollment", cb(&domain.enrollment)),
                ]),
                Value::Null,
                CONTROL_BUDGET,
                || Ok(()),
            )
            .await?;
        let described = described.require_ok()?;
        if requested != scheme_specs(field(&described.meta, "schemes"))? {
            return Err(Fault::new("CONTRACT_MISMATCH"));
        }
        let mut mapping_actions = ghrah_kernel_rs::mapping::producer(&described.meta, &requested)?;
        let mapping = {
            let mut state = self.0.borrow_mut();
            state.capacity(session, requested.len())?;
            requested
                .keys()
                .map(|name| (name.clone(), state.id("scheme")))
                .collect::<BTreeMap<_, _>>()
        };
        domain
            .peer
            .request(
                keys(&[("op", cb("bind_schemes")), ("schemes", cb(&mapping))]),
                Value::Null,
                CONTROL_BUDGET,
                || Ok(()),
            )
            .await?
            .require_ok()?;
        let mut state = self.0.borrow_mut();
        if state.stopping {
            return Err(Fault::new("SHUTTING_DOWN"));
        }
        if domain.reaped.get() || domain.state.get() != "starting" {
            return Err(Fault::new("DOMAIN_RETIRED"));
        }
        if state.revoked_domains.contains(&domain.id) {
            return Err(Fault::new("REVOKED"));
        }
        state.capacity(session, requested.len())?;
        if domain.kind == "namespace" && !mapping.contains_key("ns") {
            return Err(Fault::new("CONTRACT_MISMATCH"));
        }
        let mut roots = BTreeMap::new();
        let mut references = BTreeMap::new();
        for (name, (contract, actions)) in requested {
            let scheme = &mapping[&name];
            state.schemes.insert(
                scheme.clone(),
                Scheme {
                    id: scheme.clone(),
                    domain: Some(domain.id.clone()),
                    name: name.clone(),
                    contract,
                    actions: actions.clone(),
                    mapping_actions: mapping_actions.remove(&name).unwrap_or_default(),
                },
            );
            roots.insert(name.clone(), state.add_root(session, scheme, actions));
            references.insert(name, json!({"scheme_id": scheme, "domain_id": domain.id}));
        }
        if domain.kind == "namespace" {
            state.root = Some(mapping["ns"].clone());
        }
        *domain.schemes.borrow_mut() = mapping;
        domain.state.set("ready");
        let mut result: Meta = from_value(&cb(domain.status(0)))?;
        result.insert("scheme_handles".into(), cb(roots));
        result.insert("scheme_refs".into(), cb(references));
        *domain.registered.borrow_mut() =
            Some((registration.into(), specs.clone(), result.clone()));
        Ok(result)
    }

    pub async fn open(&self, session: &Session, meta: &Meta) -> Result<Meta> {
        let parent_id = text(meta, "base")?;
        let (parent, base, mut scheme) = self.0.borrow().target(session, parent_id)?;
        if !parent.can_open {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        let mut path = field(meta, "path")
            .as_text()
            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?
            .to_owned();
        let mut target = base.target.clone();
        for _ in 0..8 {
            let reference = scheme
                .domain
                .as_deref()
                .ok_or_else(|| Fault::new("NOT_SUPPORTED"))?;
            let domain = self.domain(reference)?;
            let raw = domain
                .peer
                .request(
                    keys(&[
                        ("op", cb("open")),
                        ("scheme_id", cb(&scheme.id)),
                        ("provider_object_id", cb(&target)),
                        ("path", cb(&path)),
                        ("principal", cb(&session.binding.principal)),
                        ("context", context(session, &scheme, &target, None)),
                    ]),
                    Value::Null,
                    CONTROL_BUDGET,
                    || {
                        self.0.borrow().check(parent_id)?;
                        if !session.active.get() || domain.state.get() != "ready" {
                            return Err(Fault::new("STALE_REFERENCE"));
                        }
                        if self.0.borrow().revoked_domains.contains(&domain.id) {
                            return Err(Fault::new("REVOKED"));
                        }
                        Ok(())
                    },
                )
                .await?;
            let raw = raw.require_ok()?;
            match text(&raw.meta, "result")? {
                "redirect" => {
                    let state = self.0.borrow();
                    let next = state
                        .schemes
                        .get(text(&raw.meta, "scheme_id")?)
                        .ok_or_else(|| Fault::new("NOT_FOUND"))?;
                    if next.domain.as_deref() != Some(text(&raw.meta, "domain_id")?) {
                        return Err(Fault::new("STALE_REFERENCE"));
                    }
                    scheme = next.clone();
                    // 精确命中挂载点时，剩余路径是空字符串。
                    path = field(&raw.meta, "path")
                        .as_text()
                        .ok_or_else(|| Fault::new("PROTOCOL_ERROR"))?
                        .into();
                    target = "root".into();
                }
                "opened" => {
                    let object = text(&raw.meta, "provider_object_id")?.to_owned();
                    let installed =
                        self.install_open(session, meta, &raw.meta, &scheme, parent_id, &object);
                    if installed.is_err() {
                        let _ = self.close_object(&scheme, &object).await;
                    }
                    return installed;
                }
                _ => return Err(Fault::new("PROTOCOL_ERROR")),
            }
        }
        Err(Fault::new("PROTOCOL_ERROR"))
    }

    fn install_open(
        &self,
        session: &Session,
        request: &Meta,
        reply: &Meta,
        scheme: &Scheme,
        parent_id: &str,
        object: &str,
    ) -> Result<Meta> {
        let grant: Meta = from_value(field(reply, "grant"))?;
        if text(&grant, "principal")? != session.binding.principal {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        let revision = field(&grant, "revision")
            .as_integer()
            .and_then(|x| u64::try_from(x).ok())
            .filter(|x| *x > 0)
            .ok_or_else(|| Fault::new("PROTOCOL_ERROR"))?;
        let grant_id = text(&grant, "grant_id")?;
        let mut expiry = number(field(&grant, "expiry"))
            .filter(|x| x.is_finite() || *x == f64::INFINITY)
            .ok_or_else(|| Fault::new("PROTOCOL_ERROR"))?;
        let depth = field(&grant, "depth_left")
            .as_integer()
            .and_then(|x| u8::try_from(x).ok())
            .filter(|x| *x <= 4)
            .ok_or_else(|| Fault::new("PROTOCOL_ERROR"))?;
        let policy = TransferPolicy::parse(field(&grant, "transfer_policy"))?;
        let allowed = string_list(field(&grant, "allowed_actions"))?;
        if !allowed.is_subset(&scheme.actions)
            || !matches!(
                policy.kind.as_str(),
                "none" | "same_principal" | "allowlist"
            )
        {
            return Err(Fault::new("PROTOCOL_ERROR"));
        }
        let actions = string_list(field(reply, "actions"))?;
        let mut actions = actions.intersection(&allowed).cloned().collect();
        if !matches!(field(request, "actions"), Value::Null) {
            let requested = string_list(field(request, "actions"))?;
            if !requested.is_subset(&actions) {
                return Err(Fault::new("ACCESS_DENIED"));
            }
            actions = requested;
        }
        let mut state = self.0.borrow_mut();
        if !session.active.get()
            || state.stopping
            || state.domains[scheme.domain.as_ref().unwrap()].state.get() != "ready"
        {
            return Err(Fault::new("STALE_REFERENCE"));
        }
        state.check(parent_id)?;
        expiry = expiry.min(state.handles[parent_id].expiry);
        if expiry <= monotonic() {
            return Err(Fault::new("EXPIRED"));
        }
        if state
            .revoked_bases
            .get(&(scheme.id.clone(), grant_id.into()))
            .is_some_and(|x| *x >= revision)
            || state
                .revoked_domains
                .contains(scheme.domain.as_ref().unwrap())
        {
            return Err(Fault::new("REVOKED"));
        }
        state.capacity(session, 1)?;
        let id = state.install(
            session,
            Handle {
                owner: session.id.clone(),
                scheme: scheme.id.clone(),
                actions,
                parent: Some(parent_id.into()),
                can_open: false,
                object: Some(Rc::new(Object {
                    root: false,
                    target: object.into(),
                    gate: Mutex::new(()),
                })),
                basis: (grant_id.into(), revision),
                expiry,
                revoked: false,
                depth_left: depth,
                transfer: policy,
                record: Rc::new(()),
            },
        );
        Ok(keys(&[
            ("handle_id", cb(id)),
            ("scheme_id", cb(&scheme.id)),
            ("domain_id", cb(&scheme.domain)),
            ("contract", cb(&scheme.contract)),
            ("basis", cb((&scheme.id, grant_id, revision))),
            ("expiry", Value::Float(expiry)),
        ]))
    }

    pub fn dup(&self, session: &Session, meta: &Meta) -> Result<Meta> {
        let parent = text(meta, "handle")?;
        let mut state = self.0.borrow_mut();
        let (mut child, _, _) = state.target(session, parent)?;
        if let Some(target) = meta.get("target_session")
            && target.as_text() != Some(&session.id)
        {
            return Err(Fault::new("NOT_SUPPORTED"));
        }
        let denied = || Fault::new("ACCESS_DENIED");
        if let Some(value) = meta.get("actions") {
            let actions = string_list(value)?;
            if !actions.is_subset(&child.actions) {
                return Err(denied());
            }
            child.actions = actions;
        }
        if let Some(value) = meta.get("expiry") {
            child.expiry = number(value)
                .filter(|n| *n > monotonic() && *n <= child.expiry)
                .ok_or_else(denied)?;
        }
        if let Some(value) = meta.get("depth_left") {
            child.depth_left = value
                .as_integer()
                .and_then(|n| u8::try_from(n).ok())
                .filter(|depth| *depth <= child.depth_left)
                .ok_or_else(denied)?;
        }
        if let Some(value) = meta.get("can_open") {
            child.can_open = value
                .as_bool()
                .filter(|open| !open || child.can_open)
                .ok_or_else(denied)?;
        }
        if let Some(value) = meta.get("transfer_policy") {
            let policy = TransferPolicy::parse(value)?;
            if policy.kind != "none"
                && (policy.kind != child.transfer.kind
                    || !policy.principals.is_subset(&child.transfer.principals))
            {
                return Err(denied());
            }
            child.transfer = policy;
        }
        state.capacity(session, 1)?;
        state.check(parent)?;
        child.parent = Some(parent.to_owned());
        child.record = Rc::new(());
        let depth = child.depth_left;
        let id = state.install(session, child);
        Ok(keys(&[
            ("handle_id", cb(id)),
            ("target_session", cb(&session.id)),
            ("parent", cb(parent)),
            ("depth_left", cb(depth)),
        ]))
    }

    pub(crate) async fn close_object(&self, scheme: &Scheme, target: &str) -> Result<()> {
        if let Some(id) = &scheme.domain {
            let domain = self.domain(id)?;
            if domain.check_live().is_ok() {
                domain
                    .peer
                    .request(
                        keys(&[
                            ("op", cb("close")),
                            ("scheme_id", cb(&scheme.id)),
                            ("provider_object_id", cb(target)),
                        ]),
                        Value::Null,
                        CONTROL_BUDGET,
                        || Ok(()),
                    )
                    .await?;
            }
        }
        Ok(())
    }

    pub async fn close(&self, session: &Session, id: &str) -> Result<Meta> {
        let object = {
            let mut state = self.0.borrow_mut();
            if session.handles.borrow_mut().remove(id) {
                let handle = state.handles.get_mut(id).unwrap();
                let object = handle.object.take();
                let scheme = handle.scheme.clone();
                state.refresh_mappings();
                object
                    .filter(|obj| !obj.root)
                    .map(|obj| (state.schemes[&scheme].clone(), obj))
            } else {
                let call = state
                    .calls
                    .get(id)
                    .filter(|call| call.session.id == session.id && call.observed.get())
                    .cloned()
                    .ok_or_else(|| Fault::new("INVALID_HANDLE"))?;
                call.observed.set(false);
                if !call.running.get() {
                    state.forget_call(id);
                }
                None
            }
        };
        if let Some((scheme, object)) = object
            && Rc::strong_count(&object) == 1
        {
            let _ = self.close_object(&scheme, &object.target).await;
        }
        Ok(keys(&[("closed", cb(true))]))
    }

    pub fn revoke(&self, session: &Session, meta: &Meta) -> Result<Meta> {
        let selector: Meta = from_value(field(meta, "selector"))?;
        let mut state = self.0.borrow_mut();
        let mut selected = None;
        let changed = match text(&selector, "type")? {
            "handle" => {
                let id = text(&selector, "handle")?;
                let target = state
                    .handles
                    .get(id)
                    .ok_or_else(|| Fault::new("INVALID_HANDLE"))?;
                if !session.bootstrap && target.owner != session.id {
                    return Err(Fault::new("ACCESS_DENIED"));
                }
                selected = Some(id);
                !target.revoked
            }
            "domain" if session.bootstrap => {
                let id = text(&selector, "domain_id")?;
                if !state.domains.contains_key(id) {
                    return Err(Fault::new("NOT_FOUND"));
                }
                if !state.revoked_domains.contains(id)
                    && state.revoked_domains.len() + state.revoked_bases.len() >= 256
                {
                    return Err(Fault::new("QUOTA_EXCEEDED"));
                }
                state.revoked_domains.insert(id.into())
            }
            "basis" if session.bootstrap => {
                let id = text(&selector, "scheme_id")?;
                if !state.schemes.contains_key(id) {
                    return Err(Fault::new("INVALID_ARGUMENT"));
                }
                let index = (id.into(), text(&selector, "grant_id")?.into());
                let revision = field(&selector, "revision")
                    .as_integer()
                    .and_then(|x| u64::try_from(x).ok())
                    .filter(|x| *x > 0)
                    .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
                if !state.revoked_bases.contains_key(&index)
                    && state.revoked_bases.len() + state.revoked_domains.len() >= 256
                {
                    return Err(Fault::new("QUOTA_EXCEEDED"));
                }
                let current = state.revoked_bases.entry(index).or_default();
                let changed = *current < revision;
                *current = (*current).max(revision);
                changed
            }
            "domain" | "basis" => return Err(Fault::new("ACCESS_DENIED")),
            _ => return Err(Fault::new("NOT_SUPPORTED")),
        };
        // 关闭只解除对象占用。仍在派生链上的已关闭记录也要计入首次撤权。
        let mut invalidated = Vec::new();
        for (id, handle) in &state.handles {
            if handle.revoked {
                continue;
            }
            let mut node = Some(id);
            while let Some(source) = node {
                let ancestor = &state.handles[source];
                if selected == Some(source.as_str()) || state.revoked(ancestor) {
                    invalidated.push(id.clone());
                    break;
                }
                node = ancestor.parent.as_ref();
            }
        }
        for id in &invalidated {
            state.handles.get_mut(id).unwrap().revoked = true;
        }
        if changed {
            state.revision += 1;
        }
        for call in state.calls.values() {
            if !call.finished() && state.check(&call.handle).is_err() {
                call.interrupt("REVOKED");
            }
        }
        state.refresh_mappings();
        let revision = state.revision;
        let mut cleanup = Vec::new();
        for id in &invalidated {
            let handle = state.handles.get_mut(id).unwrap();
            let object = handle.object.take();
            if let Some(object) = object
                && !object.root
                && Rc::strong_count(&object) == 1
            {
                let scheme = handle.scheme.clone();
                cleanup.push((state.schemes[&scheme].clone(), object));
            }
        }
        drop(state);
        let cleanup_pending = !cleanup.is_empty();
        let kernel = self.clone();
        if cleanup_pending {
            tokio::task::spawn_local(async move {
                for (scheme, object) in cleanup {
                    let _ = kernel.close_object(&scheme, &object.target).await;
                }
            });
        }
        Ok(keys(&[
            ("revision", cb(revision)),
            ("invalidated", cb(invalidated.len())),
            ("cleanup_pending", cb(cleanup_pending)),
        ]))
    }
}

fn from_value<T: serde::de::DeserializeOwned>(value: &Value) -> Result<T> {
    value
        .deserialized()
        .map_err(|_| Fault::new("PROTOCOL_ERROR"))
}

type Specs = BTreeMap<String, (String, std::collections::HashSet<String>)>;

fn scheme_specs(value: &Value) -> Result<Specs> {
    let specs = value
        .as_array()
        .filter(|items| !items.is_empty())
        .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
    let mut result = BTreeMap::new();
    for item in specs {
        let fields: Meta = from_value(item)?;
        let name = text(&fields, "name")?;
        let entry = (
            text(&fields, "contract")?.into(),
            string_list(field(&fields, "actions"))?,
        );
        if fields.len() != 3 || result.insert(name.into(), entry).is_some() {
            return Err(Fault::new("CONTRACT_MISMATCH"));
        }
    }
    Ok(result)
}
