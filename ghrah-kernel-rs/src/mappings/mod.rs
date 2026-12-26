//! 受管共享映射。控制连接只传递元数据，正文由生产方写入宿主对象。
mod host;
mod ledger;
mod production;

pub use ledger::Ledger;

use super::{
    state::{Kernel, Session, State, monotonic},
    wire::{Fault, Frame, Meta, Result, cb, field, keys, number, text},
};
use ciborium::Value;
use ghrah_kernel_rs::mapping::{WINDOW, operation};
use ledger::{Phase, Record, Transfer};
use std::{cell::RefCell, rc::Rc, time::Duration};
use tokio::sync::Notify;

pub struct Job {
    id: String,
    req: u64,
    session: String,
    generation: String,
    handle: String,
    action: String,
    domain: String,
    receiver: Option<String>,
    size: u64,
    offset: u64,
    version: Option<String>,
    transfer: Option<String>,
    context_transfer: Option<String>,
    formal: bool,
    accounted: bool,
    window: bool,
    fault: RefCell<Option<Fault>>,
    stop: Notify,
}

fn invalid() -> Fault {
    Fault::new("INVALID_ARGUMENT")
}
fn quota() -> Fault {
    Fault::new("MAPPING_QUOTA_EXCEEDED")
}
fn stale() -> Fault {
    Fault::new("STALE_REFERENCE")
}
fn unsigned(v: &Value) -> Result<u64> {
    v.as_integer()
        .and_then(|n| u64::try_from(n).ok())
        .ok_or_else(invalid)
}
fn version(v: &Value) -> Result<String> {
    v.as_text()
        .filter(|s| (1..=128).contains(&s.len()))
        .map(str::to_owned)
        .ok_or_else(invalid)
}

impl State {
    fn authorize_mapping(&self, job: &Job) -> Result<()> {
        if let Some(e) = job.fault.borrow().as_ref() {
            return Err(e.clone());
        }
        let maps = &self.mappings;
        if maps.generation.as_ref() != Some(&job.generation)
            || maps.state == "disabled"
            || maps.deadline.is_some_and(|d| d <= monotonic())
        {
            return Err(Fault::new("MAPPING_DRAIN_TIMED_OUT"));
        }
        let session = &self.sessions[&job.session];
        if !session.active.get() || !session.handles.borrow().contains(&job.handle) {
            return Err(Fault::new("INVALID_HANDLE"));
        }
        self.check(&job.handle)?;
        self.domains[&job.domain].check_live()?;
        if let Some(receiver) = &job.receiver {
            let domain = &self.domains[receiver];
            if domain.reaped.get()
                || matches!(domain.state.get(), "failed" | "stopped" | "stopping")
            {
                return Err(stale());
            }
        }
        let record = maps.records.get(&job.id).ok_or_else(stale)?;
        if monotonic() >= record.deadline {
            return Err(Fault::new("TIMED_OUT"));
        }
        Ok(())
    }

    pub fn refresh_mappings(&mut self) {
        self.mappings.prune();
        self.mappings
            .transfers
            .retain(|_, t| self.sessions[&t.session].active.get());
        let mut abort = Vec::new();
        let mut closed = Vec::new();
        for (id, r) in &self.mappings.records {
            if matches!(r.phase, Phase::Closed) {
                closed.push(id.clone());
            } else if let Err(e) = self.authorize_mapping(&r.job) {
                abort.push((id.clone(), e));
            }
        }
        for id in closed {
            let r = &self.mappings.records[&id];
            if r.lease.is_none()
                && r.job
                    .receiver
                    .as_ref()
                    .is_some_and(|d| self.domains[d].reaped.get())
            {
                self.mappings.records.remove(&id);
                self.mappings.changed.notify_waiters();
            } else {
                self.mappings.settle(&id);
            }
        }
        self.mappings.refresh_policy();
        for (id, err) in abort {
            self.mappings.abort(&id, err);
        }
    }

    fn policy_control(&mut self, session: &Session, op: &str, meta: &Meta) -> Result<Meta> {
        let cap = field(meta, "admin_cap");
        if !session.bootstrap || cap != field(&session.hello.borrow(), "proc_handle") {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        let (handle, _, scheme) = self.target(session, text(meta, "admin_cap")?)?;
        if scheme.id != "kernel.proc" || !handle.actions.contains("kill") {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        if op == "policy_configure" {
            if self.stopping {
                return Err(Fault::new("SHUTTING_DOWN"));
            }
            let ms = meta.get("drain_timeout_ms").map(unsigned).transpose()?;
            match text(meta, "mode")? {
                "enable" if ms.is_none() => self.mappings.enable()?,
                "disable" if ms.is_none_or(|v| v <= 5000) => self
                    .mappings
                    .disable(ms.unwrap_or(self.mappings.limits.drain_ms)),
                _ => return Err(invalid()),
            }
        }
        Ok(cb(self.mappings.status())
            .deserialized()
            .expect("映射策略为字典"))
    }

    fn schedule_mapping(
        &mut self,
        session: &Session,
        mut frame: Frame,
        formal: bool,
        next: bool,
    ) -> Result<(Rc<Job>, Value)> {
        let mut transfer = None;
        let generation = if next {
            let key = text(&frame.meta, "transfer")?.to_owned();
            let t = self.mappings.transfers.get(&key).ok_or_else(stale)?;
            if t.session != session.id {
                return Err(Fault::new("ACCESS_DENIED"));
            }
            self.target(session, text(&t.meta, "handle")?)?;
            if t.active.is_some() {
                return Err(Fault::new("MAPPING_WINDOW_BUSY"));
            }
            // 取出空闲序列，仅在新窗口接纳成功时放回。失败即终止序列。
            let t = self.mappings.transfers.remove(&key).unwrap();
            frame.meta.extend(t.meta);
            frame.opaque_payload = t.payload;
            transfer = Some(key);
            self.mappings.generation.clone().ok_or_else(stale)?
        } else {
            self.mappings.start()?.to_owned()
        };
        let meta = &frame.meta;
        let handle = text(meta, "handle")?;
        let (source, _, scheme) = self.target(session, handle)?;
        let domain = scheme.domain.ok_or_else(|| Fault::new("NOT_SUPPORTED"))?;
        let action = text(meta, "action")?;
        if !source.actions.contains(action) {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        if formal {
            if scheme.mapping_actions.is_empty() {
                return Err(Fault::new("NOT_SUPPORTED"));
            }
            if !scheme.mapping_actions.contains(action) {
                return Err(Fault::new("ACCESS_DENIED"));
            }
        }
        let mode = field(meta, "mapping_mode");
        let accounted = !matches!(mode, Value::Null);
        let window = match mode {
            Value::Text(s) if s == "window" => true,
            Value::Text(s) if s == "snapshot" => false,
            Value::Null if !formal => false,
            _ if formal => return Err(Fault::new("NOT_SUPPORTED")),
            _ => return Err(invalid()),
        };
        let mut size = unsigned(field(meta, "capacity"))?;
        if size == 0 || size > isize::MAX as u64 || (!accounted && size > WINDOW) {
            return Err(invalid());
        }
        let limits = &self.mappings.limits;
        if window && !self.mappings.formal {
            size = size.min(limits.window);
        }
        if size
            > if window {
                limits.window
            } else {
                limits.snapshot
            }
        {
            return Err(quota());
        }
        let offset = meta.get("offset").map(unsigned).transpose()?.unwrap_or(0);
        let expected = match field(meta, "version") {
            Value::Null => None,
            v => Some(version(v)?),
        };
        let now = monotonic();
        let deadline = match meta.get("deadline") {
            None => f64::INFINITY,
            Some(v) => number(v).filter(|n| n.is_finite()).ok_or_else(invalid)?,
        }
        .min(source.expiry);
        let deadline = if self.mappings.formal {
            deadline.min(now + limits.establish_ms as f64 / 1000.)
        } else {
            deadline
        };
        if deadline <= now {
            return Err(Fault::new("TIMED_OUT"));
        }
        let context_transfer = if window && !formal {
            Some(version(field(meta, "mapping_transfer"))?)
        } else {
            None
        };
        if formal && window && !next {
            if self.mappings.transfers.len() as u64 >= limits.waiters {
                return Err(quota());
            }
            transfer = Some(format!("{}:{}", generation, self.id("mapping-transfer")));
        }
        let id = format!("{}:{}", generation, self.id("mapping"));
        let job = Rc::new(Job {
            id: id.clone(),
            session: session.id.clone(),
            req: frame.req_id,
            generation,
            handle: handle.into(),
            action: action.into(),
            domain,
            receiver: session.domain.clone(),
            size,
            offset,
            version: expected,
            context_transfer: context_transfer.or_else(|| transfer.clone()),
            transfer: transfer.clone(),
            formal,
            window,
            accounted,
            fault: RefCell::new(None),
            stop: Notify::new(),
        });
        let maps = &mut self.mappings;
        if !maps.fits(&job) && (!accounted || maps.waiters() as u64 >= maps.limits.waiters) {
            return Err(quota());
        }
        if let Some(key) = transfer {
            let mut saved = frame.meta;
            saved.remove("deadline");
            maps.transfers.insert(
                key,
                Transfer {
                    session: session.id.clone(),
                    meta: saved,
                    payload: frame.opaque_payload.clone(),
                    active: Some(id.clone()),
                    receipt: None,
                    expires: f64::INFINITY,
                },
            );
        }
        maps.timer.notify_one();
        maps.records.insert(
            id,
            Record {
                job: job.clone(),
                phase: Phase::Queued,
                deadline,
                lease: None,
                producing: true,
                evidence: Default::default(),
            },
        );
        Ok((job, frame.opaque_payload))
    }
}

impl Kernel {
    pub async fn mapping(&self, session: &Session, frame: Frame) -> Result<Meta> {
        let meta = &frame.meta;
        let formal = field(meta, "op").as_text() == Some("shared_mapping");
        let (job, payload) = {
            let mut state = self.0.borrow_mut();
            state.refresh_mappings();
            let negotiated = session.hello.borrow().contains_key("shared_mapping");
            let (op, arg) = if formal {
                let op = operation(meta, &frame.opaque_payload)?;
                if op.starts_with("policy_") {
                    return state.policy_control(session, op, meta);
                }
                if !negotiated {
                    return Err(Fault::new("NOT_SUPPORTED"));
                }
                (
                    op,
                    field(
                        meta,
                        if op == "cancel" {
                            "request_id"
                        } else {
                            "reference"
                        },
                    ),
                )
            } else {
                if !state.mappings.legacy || negotiated {
                    return Err(Fault::new("NOT_SUPPORTED"));
                }
                if let Some(v) = meta.get("cancel_mapping") {
                    ("cancel", v)
                } else if let Some(v) = meta.get("claim_mapping") {
                    ("confirm", v)
                } else if let Some(v) = meta.get("release_mapping") {
                    ("release", v)
                } else {
                    ("create", &Value::Null)
                }
            };
            let maps = &mut state.mappings;
            match op {
                "cancel" => {
                    let req = unsigned(arg)?;
                    if req == 0 {
                        return Err(invalid());
                    }
                    return Ok(keys(&[("cancelled", cb(maps.cancel(&session.id, req)))]));
                }
                "confirm" | "release" | "query" => {
                    return maps.disposition(&session.id, arg.as_text().ok_or_else(invalid)?, op);
                }
                "close_transfer" => {
                    let key = text(meta, "transfer")?;
                    if maps
                        .transfers
                        .get(key)
                        .is_some_and(|t| t.session != session.id)
                    {
                        return Err(Fault::new("ACCESS_DENIED"));
                    }
                    let removed = maps.transfers.remove(key);
                    if let Some(id) = removed.as_ref().and_then(|t| t.active.as_deref()) {
                        maps.abort(id, Fault::new("CANCELLED"));
                    }
                    return Ok(keys(&[("closed", cb(removed.is_some()))]));
                }
                _ => {}
            }
            state.schedule_mapping(session, frame, formal, op == "next")?
        };
        let result = self.produce_mapping(&job, session, payload).await;
        if let Err(e) = &result {
            self.0.borrow_mut().mappings.abort(&job.id, e.clone());
        }
        result
    }

    pub async fn maintain_mappings(&self) {
        loop {
            let (signal, sleep) = {
                let mut state = self.0.borrow_mut();
                state.refresh_mappings();
                let maps = &state.mappings;
                let busy = !maps.records.is_empty() || maps.state == "draining";
                (maps.timer.clone(), if busy { 0.02 } else { 60. })
            };
            tokio::select! {
                _=signal.notified()=>{},
                _=tokio::time::sleep(Duration::from_secs_f64(sleep))=>{},
            }
        }
    }
}
