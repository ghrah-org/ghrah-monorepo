use std::{
    cell::{Cell, RefCell},
    collections::{BTreeMap, HashMap, HashSet, VecDeque},
    rc::Rc,
};

use ciborium::Value;
use serde_json::json;
use tokio::sync::{Mutex, Notify};

use super::{
    calls::Call,
    config::{Binding, Host},
    processes::Domain,
    wire::{Fault, Meta, Result, cb, keys},
};

#[derive(Clone)]
pub struct Kernel(pub Rc<RefCell<State>>);

pub struct State {
    pub host: Host,
    pub mappings: super::mappings::Ledger,
    pub version: String,
    serial: u64,
    pub root: Option<String>,
    pub sessions: HashMap<String, Rc<Session>>,
    pub domains: BTreeMap<String, Rc<Domain>>,
    pub launches: HashMap<(String, String), String>,
    pub schemes: HashMap<String, Scheme>,
    pub handles: HashMap<String, Handle>,
    pub calls: HashMap<String, Rc<Call>>,
    pub policy: HashMap<String, serde_json::Value>,
    pub policy_acks: VecDeque<serde_json::Value>,
    pub revoked_domains: HashSet<String>,
    pub revoked_bases: HashMap<(String, String), u64>,
    pub revision: u64,
    pub fact_revision: u64,
    pub stopping: bool,
    pub exit: Rc<Notify>,
    pub shutdown_report: Option<serde_json::Value>,
    pub registering: Rc<Mutex<()>>,
}

pub struct Session {
    pub id: String,
    pub binding: Binding,
    pub domain: Option<String>,
    pub bootstrap: bool,
    pub active: Cell<bool>,
    pub invocation_records: Cell<usize>,
    pub hello: RefCell<Meta>,
    pub handles: RefCell<HashSet<String>>,
    pub supervision: RefCell<VecDeque<serde_json::Value>>,
    pub supervision_gap: Cell<bool>,
    pub supervision_waiting: Cell<bool>,
    pub events: RefCell<VecDeque<Value>>,
    pub system_waiting: Cell<bool>,
    pub changed: Notify,
}

#[derive(Clone)]
pub struct Scheme {
    pub id: String,
    pub domain: Option<String>,
    pub name: String,
    pub contract: String,
    pub actions: HashSet<String>,
    pub mapping_actions: HashSet<String>,
}

pub struct Object {
    pub root: bool,
    pub target: String,
    pub gate: Mutex<()>,
}

#[derive(Clone)]
pub struct Handle {
    pub owner: String,
    pub scheme: String,
    pub actions: HashSet<String>,
    pub object: Option<Rc<Object>>,
    pub parent: Option<String>,
    pub can_open: bool,
    pub basis: (String, u64),
    pub expiry: f64,
    pub revoked: bool,
    pub depth_left: u8,
    pub transfer: TransferPolicy,
    // 异步 open 持有源句柄的副本，关闭后仍需保留该记录以复核授权。
    pub record: Rc<()>,
}

#[derive(Clone)]
pub struct TransferPolicy {
    pub kind: String,
    pub principals: HashSet<String>,
}

impl State {
    pub fn record_call(&mut self, call: Rc<Call>) {
        let session = call.session.clone();
        let old = self.calls.insert(call.id.clone(), call);
        debug_assert!(old.is_none());
        session
            .invocation_records
            .set(session.invocation_records.get() + 1);
    }

    pub fn forget_call(&mut self, id: &str) {
        if let Some(call) = self.calls.remove(id) {
            let count = &call.session.invocation_records;
            count.set(count.get() - 1);
        }
    }

    pub fn id(&mut self, label: &str) -> String {
        self.serial += 1;
        format!("{label}:{}", self.serial)
    }

    pub fn capacity(&mut self, session: &Session, count: usize) -> Result<()> {
        // 仅在记录额度不足时回收。关闭的祖先仍可能决定派生句柄与调用的交付资格。
        if self.handles.len() + count > 2048 {
            let mut retained = HashSet::new();
            for owner in self.sessions.values() {
                retained.extend(owner.handles.borrow().iter().cloned());
            }
            retained.extend(self.calls.values().map(|call| call.handle.clone()));
            for (id, handle) in &self.handles {
                if handle.object.is_some() || Rc::strong_count(&handle.record) > 1 {
                    retained.insert(id.clone());
                }
            }
            for id in retained.clone() {
                let mut cursor = self.handles[&id].parent.as_ref();
                while let Some(parent) = cursor {
                    if !retained.insert(parent.clone()) {
                        break;
                    }
                    cursor = self.handles[parent].parent.as_ref();
                }
            }
            self.handles.retain(|id, _| retained.contains(id));
        }
        if self.handles.len() + count > 2048 || session.handles.borrow().len() + count > 64 {
            return Err(Fault::new("QUOTA_EXCEEDED"));
        }
        Ok(())
    }

    pub fn install(&mut self, session: &Session, handle: Handle) -> String {
        let id = self.id("handle");
        self.handles.insert(id.clone(), handle);
        session.handles.borrow_mut().insert(id.clone());
        id
    }

    pub fn add_root(
        &mut self,
        session: &Session,
        scheme: &str,
        actions: HashSet<String>,
    ) -> String {
        self.install(
            session,
            Handle {
                owner: session.id.clone(),
                scheme: scheme.into(),
                actions,
                parent: None,
                can_open: true,
                object: Some(Rc::new(Object {
                    root: true,
                    target: "root".into(),
                    gate: Mutex::new(()),
                })),
                basis: ("root".into(), 1),
                expiry: f64::INFINITY,
                revoked: false,
                depth_left: 0,
                transfer: TransferPolicy {
                    kind: "none".into(),
                    principals: HashSet::new(),
                },
                record: Rc::new(()),
            },
        )
    }

    pub fn revoked(&self, record: &Handle) -> bool {
        record.revoked
            || self
                .revoked_bases
                .get(&(record.scheme.clone(), record.basis.0.clone()))
                .is_some_and(|revision| *revision >= record.basis.1)
            || self.schemes[&record.scheme]
                .domain
                .as_ref()
                .is_some_and(|domain| self.revoked_domains.contains(domain))
    }

    pub fn check(&self, id: &str) -> Result<()> {
        let mut cursor = Some(id);
        let now = monotonic();
        while let Some(id) = cursor {
            let record = self
                .handles
                .get(id)
                .ok_or_else(|| Fault::new("INVALID_HANDLE"))?;
            if self.revoked(record) {
                return Err(Fault::new("REVOKED"));
            }
            if record.expiry <= now {
                return Err(Fault::new("EXPIRED"));
            }
            cursor = record.parent.as_deref();
        }
        Ok(())
    }

    pub fn target(&self, session: &Session, id: &str) -> Result<(Handle, Rc<Object>, Scheme)> {
        if !session.active.get() || !session.handles.borrow().contains(id) {
            return Err(Fault::new("INVALID_HANDLE"));
        }
        self.check(id)?;
        let handle = self.handles[id].clone();
        let object = handle
            .object
            .clone()
            .ok_or_else(|| Fault::new("INVALID_HANDLE"))?;
        let scheme = self.schemes[&handle.scheme].clone();
        if let Some(domain) = &scheme.domain {
            let target = &self.domains[domain];
            target.check_live()?;
            if target.state.get() != "ready" {
                return Err(Fault::new("PROVIDER_UNAVAILABLE"));
            }
        }
        Ok((handle, object, scheme))
    }

    pub fn stats(&self) -> serde_json::Value {
        let mut objects: HashSet<_> = self
            .handles
            .values()
            .filter_map(|h| h.object.as_ref().map(Rc::as_ptr))
            .collect();
        objects.extend(
            self.calls
                .values()
                .filter_map(|call| call.object.upgrade().map(|obj| Rc::as_ptr(&obj))),
        );
        let mut stats = json!({
            "kernel_pid": std::process::id(), "version": self.version,
            "domains_live": self.domains.values().filter(|domain| !domain.reaped.get()).count(),
            "domains_reaped": self.domains.values().filter(|domain| domain.reaped.get()).count(),
            "sessions_active": self.sessions.values().filter(|session| session.active.get()).count(),
            "handles": self.sessions.values().map(|s| s.handles.borrow().len()).sum::<usize>(),
            "objects": objects.len(),
            "event_waiters": self.sessions.values().filter(|s| s.system_waiting.get()).count(),
            "supervision_waiters": self.sessions.values().filter(|s| s.supervision_waiting.get()).count(),
            "pending_install_events": self.sessions.values().map(|s| s.events.borrow().len()).sum::<usize>(),
            "invocations": self.calls.len(), "inflight": self.calls.values().filter(|call| call.running.get()).count(),
            "reference_records": self.handles.len(), "policy_requests": self.policy.len(), "revocation_revision": self.revision,
            "revocation_tombstones": self.revoked_domains.len() + self.revoked_bases.len(),
        });
        stats
            .as_object_mut()
            .unwrap()
            .extend(self.mappings.stats().as_object().unwrap().clone());
        stats
    }
}

impl Kernel {
    pub fn new(host: Host, version: String) -> Result<Self> {
        let mut schemes = HashMap::new();
        for (name, actions) in [
            (
                "kernel.proc",
                &[
                    "spawn",
                    "kill",
                    "status",
                    "wait",
                    "drain",
                    "retire",
                    "snapshot",
                    "ack_policy",
                ][..],
            ),
            ("kernel.sys", &["info", "stats"][..]),
            ("kernel.time", &["now"][..]),
        ] {
            schemes.insert(
                name.into(),
                Scheme {
                    id: name.into(),
                    domain: None,
                    name: name.into(),
                    contract: name.into(),
                    actions: strings(actions),
                    mapping_actions: HashSet::new(),
                },
            );
        }
        Ok(Self(Rc::new(RefCell::new(State {
            mappings: super::mappings::Ledger::new()?,
            host,
            version,
            serial: 0,
            root: None,
            sessions: HashMap::new(),
            domains: BTreeMap::new(),
            launches: HashMap::new(),
            schemes,
            handles: HashMap::new(),
            calls: HashMap::new(),
            policy: HashMap::new(),
            policy_acks: VecDeque::new(),
            revoked_domains: HashSet::new(),
            revoked_bases: HashMap::new(),
            revision: 0,
            fact_revision: 0,
            stopping: false,
            exit: Rc::new(Notify::new()),
            shutdown_report: None,
            registering: Rc::new(Mutex::new(())),
        }))))
    }

    pub fn supervision(&self, mut event: serde_json::Value) {
        let mut state = self.0.borrow_mut();
        state.fact_revision += 1;
        event["revision"] = json!(state.fact_revision);
        for session in state.sessions.values() {
            if session.active.get() && session.bootstrap {
                let mut queue = session.supervision.borrow_mut();
                if queue.len() < 32 {
                    queue.push_back(event.clone());
                } else {
                    session.supervision_gap.set(true);
                }
                session.changed.notify_waiters();
            }
        }
    }

    pub fn admit(
        &self,
        binding: Binding,
        domain: Option<String>,
        bootstrap: bool,
        needs_root: bool,
        offer: &Meta,
    ) -> Result<Rc<Session>> {
        let mut state = self.0.borrow_mut();
        if state.stopping {
            return Err(Fault::new("SHUTTING_DOWN"));
        }
        let reader = ghrah_kernel_rs::mapping::reader(offer)?;
        let root = state
            .root
            .clone()
            .filter(|_| binding.resolution_scope.is_some());
        if needs_root && root.is_none() {
            return Err(Fault::new("PROVIDER_UNAVAILABLE"));
        }
        let session = Rc::new(Session {
            id: state.id("session"),
            binding,
            domain,
            bootstrap,
            active: Cell::new(true),
            invocation_records: Cell::new(0),
            hello: RefCell::new(Meta::new()),
            handles: RefCell::new(HashSet::new()),
            supervision: RefCell::new(VecDeque::new()),
            supervision_gap: Cell::new(false),
            supervision_waiting: Cell::new(false),
            events: RefCell::new(VecDeque::new()),
            system_waiting: Cell::new(false),
            changed: Notify::new(),
        });
        state.capacity(
            &session,
            2 + usize::from(root.is_some()) + usize::from(bootstrap),
        )?;
        let sys_actions = if session.binding.diagnostics {
            strings(&["info", "stats"])
        } else {
            strings(&["info"])
        };
        let time = state.add_root(&session, "kernel.time", strings(&["now"]));
        let sys = state.add_root(&session, "kernel.sys", sys_actions);
        let root = root.map(|scheme| {
            let id = state.add_root(&session, &scheme, HashSet::new());
            let target = session.binding.resolution_scope.clone().unwrap();
            state.handles.get_mut(&id).unwrap().object = Some(Rc::new(Object {
                root: true,
                target,
                gate: Mutex::new(()),
            }));
            id
        });
        let mut hello = keys(&[
            ("session_id", cb(&session.id)),
            ("version", cb(&state.version)),
            ("kernel_pid", cb(std::process::id())),
            ("principal", cb(&session.binding.principal)),
            ("domain_id", cb(&session.domain)),
            ("system_events", cb(state.id("system_events"))),
            ("resolution_scope", cb(&session.binding.resolution_scope)),
            ("ns_root_handle", cb(root)),
            ("sys_handle", cb(sys)),
            ("time_handle", cb(time)),
        ]);
        if bootstrap {
            let actions = state.schemes["kernel.proc"].actions.clone();
            hello.insert(
                "proc_handle".into(),
                cb(state.add_root(&session, "kernel.proc", actions)),
            );
            hello.insert(
                "supervision_events".into(),
                cb(state.id("supervision_events")),
            );
        }
        hello.extend(
            state
                .mappings
                .capabilities(session.domain.is_some(), reader, bootstrap),
        );
        *session.hello.borrow_mut() = hello;
        state.sessions.insert(session.id.clone(), session.clone());
        Ok(session)
    }
}

pub fn strings(values: &[&str]) -> HashSet<String> {
    values.iter().map(|text| (*text).into()).collect()
}

pub fn string_list(value: &Value) -> Result<HashSet<String>> {
    value
        .as_array()
        .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?
        .iter()
        .map(|item| {
            item.as_text()
                .map(str::to_owned)
                .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))
        })
        .collect()
}

pub fn monotonic() -> f64 {
    let mut now = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // CLOCK_MONOTONIC 与同机 Python 客户端的截止时间共用时钟。
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut now) };
    now.tv_sec as f64 + now.tv_nsec as f64 / 1e9
}
