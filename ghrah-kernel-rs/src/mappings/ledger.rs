//! 额度、接纳代与结算由同一份记录驱动。宿主租约仍在时，撤销交付不解除占额。
use super::super::{
    state::monotonic,
    wire::{Fault, Meta, Result, cb, keys},
};
use super::{
    Job,
    host::{self, Lease, Offer},
};
use ciborium::Value;
use ghrah_kernel_rs::mapping::{Limits, Usage};
use serde_json::json;
use std::{
    collections::{HashMap, VecDeque},
    env,
    rc::Rc,
};
use tokio::sync::Notify;

pub enum Phase {
    Queued,
    Producing,
    Offering(Option<Offer>),
    Closed,
}

#[derive(Default)]
pub struct Evidence {
    pub delivered: bool,
    confirmed: bool,
    returned: bool,
    reason: Option<String>,
}
impl Evidence {
    fn status(&self, bytes: u64) -> Meta {
        keys(&[
            ("reserved_bytes", cb(bytes)),
            ("host_delivered", cb(self.delivered)),
            ("sdk_confirmed", cb(self.confirmed)),
            ("sdk_returned", cb(self.returned)),
            ("host_released", cb(bytes == 0)),
            (
                "release_evidence",
                cb((bytes == 0).then_some("host_lease_closed")),
            ),
            ("end_reason", cb(&self.reason)),
        ])
    }
}

pub struct Record {
    pub job: Rc<Job>,
    pub phase: Phase,
    pub lease: Option<Lease>,
    pub deadline: f64,
    pub producing: bool,
    pub evidence: Evidence,
}
impl Record {
    pub fn pending(&self) -> bool {
        matches!(self.phase, Phase::Producing | Phase::Offering(_))
    }
    fn charged(&self) -> bool {
        !matches!(self.phase, Phase::Queued)
    }
}

struct Finished {
    reference: String,
    session: String,
    transfer: Option<String>,
    evidence: Evidence,
    expires: f64,
}

pub struct Transfer {
    pub session: String,
    pub meta: Meta,
    pub payload: Value,
    pub active: Option<String>,
    pub receipt: Option<(u64, bool, String)>,
    pub expires: f64,
}

pub struct Ledger {
    pub formal: bool,
    pub legacy: bool,
    pub limits: Limits,
    pub generation: Option<String>,
    pub state: &'static str,
    pub deadline: Option<f64>,
    timed_out: bool,
    revoked: usize,
    pub records: HashMap<String, Record>,
    pub transfers: HashMap<String, Transfer>,
    finished: VecDeque<Finished>,
    pub changed: Rc<Notify>,
    pub timer: Rc<Notify>,
}

impl Ledger {
    pub fn new() -> Result<Self> {
        let formal = env::var("GHRAH_SHARED_MAPPING").as_deref() == Ok("1")
            && std::path::Path::new("/proc/self/fd").is_dir();
        let legacy = env::var("GHRAH_SHARED_MAPPING_LEGACY").as_deref() == Ok("1");
        let enabled = match env::var("GHRAH_MAPPING_ADMISSION").as_deref() {
            Ok("disabled") => false,
            Ok("enabled") | Err(env::VarError::NotPresent) => formal || legacy,
            _ => return Err(Fault::new("INVALID_ARGUMENT")),
        };
        let mut ledger = Self {
            formal,
            legacy,
            limits: Limits::load(formal)?,
            generation: None,
            state: "disabled",
            deadline: None,
            timed_out: false,
            revoked: 0,
            records: HashMap::new(),
            transfers: HashMap::new(),
            finished: VecDeque::new(),
            changed: Rc::new(Notify::new()),
            timer: Rc::new(Notify::new()),
        };
        if enabled {
            ledger.enable()?;
        }
        Ok(ledger)
    }

    pub fn enable(&mut self) -> Result<()> {
        if !self.formal && !self.legacy {
            return Err(Fault::new("NOT_SUPPORTED"));
        }
        if self.state == "draining" {
            return Err(Fault::new("MAPPING_POLICY_CONFLICT"));
        }
        if self.state == "disabled" {
            self.generation = Some(host::hex(&host::random::<16>()?));
            self.state = "enabled";
            self.deadline = None;
            self.timed_out = false;
            self.revoked = 0;
        }
        Ok(())
    }
    pub fn disable(&mut self, ms: u64) {
        if self.state == "disabled" {
            return;
        }
        let deadline = monotonic() + ms.min(self.limits.drain_ms) as f64 / 1000.;
        self.deadline = Some(self.deadline.unwrap_or(deadline).min(deadline));
        self.state = "draining";
        self.timer.notify_one();
        self.refresh_policy();
        self.changed.notify_waiters();
    }
    pub fn start(&self) -> Result<&str> {
        self.generation
            .as_deref()
            .filter(|_| self.state == "enabled")
            .ok_or_else(|| Fault {
                code: "MAPPING_ADMISSION_CLOSED".into(),
                message: "安装代已关闭新映射接纳".into(),
            })
    }
    pub fn refresh_policy(&mut self) {
        if self.state != "draining" {
            return;
        }
        let live = !self.transfers.is_empty()
            || self
                .records
                .values()
                .any(|r| Some(&r.job.generation) == self.generation.as_ref());
        if live && self.deadline.is_some_and(|d| monotonic() < d) {
            return;
        }
        self.state = "disabled";
        self.timed_out = live;
        self.transfers.clear();
        let pending: Vec<_> = self
            .records
            .iter()
            .filter(|(_, r)| !matches!(r.phase, Phase::Closed))
            .map(|(id, _)| id.clone())
            .collect();
        self.revoked = pending.len();
        for id in pending {
            self.abort(&id, Fault::new("MAPPING_DRAIN_TIMED_OUT"));
        }
    }
    pub fn status(&self) -> serde_json::Value {
        json!({
            "state": self.state,
            "admission_generation": self.generation,
            "drain_deadline": self.deadline,
            "drain_limit_ms": self.limits.drain_ms,
            "drain_timed_out": self.timed_out,
            "revoked_establishments": self.revoked,
            "pending_establishments": self.records.values().filter(|r| !matches!(r.phase, Phase::Closed)).count(),
            "live_transfers": self.transfers.len(),
            "reserved_bytes": self.reserved()
        })
    }

    pub fn capabilities(&self, managed: bool, reader: bool, bootstrap: bool) -> Meta {
        let mut meta = Meta::new();
        if bootstrap {
            meta.insert("mapping_policy_version".into(), cb(1));
        }
        if self.state != "enabled" {
            return meta;
        }
        let l = &self.limits;
        if self.formal && managed && reader {
            let selected = json!({
                "role": "reader",
                "version": 1,
                "backend": ghrah_kernel_rs::mapping::BACKEND,
                "admission_generation": self.generation,
                "modes": ["snapshot", "window"],
                "window_bytes": l.window,
                "snapshot_max_bytes": l.snapshot,
                "global_inflight_bytes": l.bytes,
                "session_inflight_bytes": l.session_bytes,
                "producer_inflight_bytes": l.producer_bytes,
                "receiver_inflight_bytes": l.receiver_bytes,
                "global_objects": l.objects,
                "session_objects": l.session_objects,
                "domain_objects": l.domain_objects,
                "max_waiters": l.waiters,
                "max_transfers": l.waiters,
                "establish_timeout_ms": l.establish_ms
            });
            meta.insert("shared_mapping".into(), cb(selected));
        } else if self.legacy {
            meta.insert("mapping_v2".into(), cb(json!({"window_bytes":l.window})));
        }
        meta
    }

    pub fn fits(&self, job: &Job) -> bool {
        let [mut global, mut owner, mut producer, mut receiver] =
            std::array::from_fn(|_| Usage::default());
        for r in self.records.values().filter(|r| r.charged()) {
            let j = &r.job;
            global.add(j.size);
            if j.session == job.session {
                owner.add(j.size);
            }
            if j.domain == job.domain && r.producing {
                producer.add(j.size);
            }
            if j.receiver == job.receiver {
                receiver.add(j.size);
            }
        }
        let l = &self.limits;
        global.fits(job.size, l.objects, l.bytes)
            && owner.fits(job.size, l.session_objects, l.session_bytes)
            && producer.fits(job.size, l.domain_objects, l.producer_bytes)
            && receiver.fits(job.size, l.domain_objects, l.receiver_bytes)
    }
    pub fn waiters(&self) -> usize {
        self.records.values().filter(|r| !r.charged()).count()
    }
    fn reserved(&self) -> u64 {
        self.records
            .values()
            .filter(|r| r.charged())
            .map(|r| r.job.size)
            .sum()
    }
    pub fn stats(&self) -> serde_json::Value {
        let sum = |test: fn(&Record) -> bool| {
            self.records
                .values()
                .filter(|r| r.charged() && test(r))
                .map(|r| r.job.size)
                .sum::<u64>()
        };
        json!({
            "pending_mappings":self.records.values().filter(|r|r.pending()).count(),
            "mapping_waiters":self.waiters(),"mapping_reserved_bytes":self.reserved(),
            "mapping_producing_bytes":sum(|r|r.producing),
            "mapping_receiver_held_bytes":sum(|r|r.evidence.delivered),
            "mapping_awaiting_host_release_bytes":sum(|r| matches!(r.phase,Phase::Closed) && r.lease.is_some()),
            "mapping_delivered":self.records.values().filter(|r|r.evidence.delivered).count(),
            "mapping_delivery_unknown":self.records.values().filter(|r|r.evidence.delivered&&!r.evidence.confirmed).count()
        })
    }

    pub fn cancel(&mut self, session: &str, req: u64) -> bool {
        let key = self
            .records
            .iter()
            .find(|(_, r)| {
                r.job.session == session && r.job.req == req && !matches!(r.phase, Phase::Closed)
            })
            .map(|(id, _)| id.clone());
        if let Some(id) = key {
            self.abort(&id, Fault::new("CANCELLED"));
            true
        } else {
            false
        }
    }
    pub fn abort(&mut self, id: &str, fault: Fault) {
        let Some(r) = self.records.get_mut(id) else {
            return;
        };
        if matches!(r.phase, Phase::Closed) {
            return;
        }
        if let Some(t) = &r.job.transfer {
            self.transfers.remove(t);
        }
        r.evidence.reason = Some(fault.code.clone());
        *r.job.fault.borrow_mut() = Some(fault);
        r.job.stop.notify_waiters();
        if r.lease.is_none() {
            self.records.remove(id);
        } else {
            r.phase = Phase::Closed;
            self.settle(id);
        }
        self.changed.notify_waiters();
    }
    pub fn delivered(&mut self, id: &str) {
        let r = self.records.get_mut(id).unwrap();
        r.phase = Phase::Closed;
        r.evidence.delivered = true;
        r.evidence.reason = Some("awaiting_return".into());
        if !self.formal {
            r.lease = None;
            if !r.job.accounted {
                self.records.remove(id);
                self.changed.notify_waiters();
            }
        }
    }
    fn advance(&mut self, transfer: &str, returned: bool) {
        let Some(t) = self.transfers.get_mut(transfer) else {
            return;
        };
        t.expires = monotonic() + 60.;
        if !returned {
            return;
        }
        if let Some((offset, false, version)) = t.receipt.take() {
            t.meta.insert("offset".into(), cb(offset));
            t.meta.insert("version".into(), cb(version));
            t.active = None;
        } else {
            self.transfers.remove(transfer);
        }
    }
    pub fn settle(&mut self, id: &str) {
        let Some(r) = self.records.get(id) else {
            return;
        };
        if !matches!(r.phase, Phase::Closed) || !r.lease.as_ref().is_some_and(Lease::released) {
            return;
        }
        let mut r = self.records.remove(id).unwrap();
        if r.evidence.delivered {
            r.evidence.reason = Some(
                if r.evidence.returned {
                    "returned"
                } else {
                    "host_release_without_return"
                }
                .into(),
            );
            if let Some(t) = &r.job.transfer {
                self.advance(t, r.evidence.returned);
            }
        }
        if self.formal {
            self.finished.push_back(Finished {
                reference: id.into(),
                session: r.job.session.clone(),
                transfer: r.job.transfer.clone(),
                expires: monotonic() + 60.,
                evidence: r.evidence,
            });
            self.prune();
        }
        self.changed.notify_waiters();
    }
    pub fn prune(&mut self) {
        let now = monotonic();
        while self.finished.len() > 256 || self.finished.front().is_some_and(|f| f.expires <= now) {
            self.finished.pop_front();
        }
        self.transfers.retain(|_, t| t.expires > now);
    }
    pub fn reason(&self, id: &str) -> Option<&str> {
        self.records
            .get(id)
            .map(|r| &r.evidence)
            .or_else(|| {
                self.finished
                    .iter()
                    .find(|r| r.reference == id)
                    .map(|r| &r.evidence)
            })
            .and_then(|e| e.reason.as_deref())
    }
    pub fn disposition(&mut self, session: &str, id: &str, op: &str) -> Result<Meta> {
        let unknown = || Fault::new("MAPPING_DELIVERY_UNKNOWN");
        let denied = || Fault::new("ACCESS_DENIED");
        let released = |yes| Ok(keys(&[("released", cb(yes))]));
        if let Some(r) = self.records.get_mut(id) {
            if session != r.job.session {
                return Err(denied());
            }
            if op == "query" {
                if !r.charged() {
                    return Err(unknown());
                }
                return Ok(r.evidence.status(r.job.size));
            }
            if !r.evidence.delivered {
                return Err(denied());
            }
            if op == "confirm" {
                r.evidence.confirmed = true;
                return Ok(keys(&[("claimed", cb(true))]));
            }
            if std::mem::replace(&mut r.evidence.returned, true) {
                return released(false);
            }
            if self.formal {
                self.settle(id);
            } else {
                self.records.remove(id);
                self.changed.notify_waiters();
            }
            return released(true);
        }
        if op == "confirm" {
            return Err(unknown());
        }
        let Some(done) = self.finished.iter_mut().find(|f| f.reference == id) else {
            return if op == "release" {
                released(false)
            } else {
                Err(unknown())
            };
        };
        if done.session != session {
            return Err(denied());
        }
        if op == "query" {
            return Ok(done.evidence.status(0));
        }
        if !done.evidence.delivered || done.evidence.returned {
            return released(false);
        }
        done.evidence.returned = true;
        done.evidence.reason = Some("returned".into());
        if let Some(t) = done.transfer.clone() {
            self.advance(&t, true);
        }
        released(true)
    }
}
