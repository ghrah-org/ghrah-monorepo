//! 两次宿主交接分别绑定到精确的生产进程与接收进程。
use super::super::{
    processes::Domain,
    resources::context,
    state::{Kernel, Object, Scheme, Session, monotonic},
    wire::{Fault, Meta, Result, cb, field, keys},
};
use super::{
    Job, Phase,
    host::{Lease, Offer},
    stale, unsigned, version,
};
use ciborium::Value;
use std::{rc::Rc, time::Duration};

impl Kernel {
    async fn reserve(&self, job: &Job) -> Result<()> {
        let changed = self.0.borrow().mappings.changed.clone();
        loop {
            let signal = changed.notified();
            {
                let mut state = self.0.borrow_mut();
                state.authorize_mapping(job)?;
                let maps = &mut state.mappings;
                if maps.fits(job) {
                    let r = maps.records.get_mut(&job.id).ok_or_else(stale)?;
                    r.lease = Some(Lease::new(job.size)?);
                    r.phase = Phase::Producing;
                    return Ok(());
                }
            }
            signal.await;
        }
    }

    // 从资格复核到 sendmsg 不能让出执行器。租约观察描述由账本保留。
    async fn handoff(&self, job: &Job, offer: Offer, pid: Option<u32>, write: bool) -> Result<()> {
        self.0.borrow().authorize_mapping(job)?;
        let stream = tokio::select! {
            result=offer.accept(pid)=>result?,
            _=job.stop.notified()=>return Err(job.failure()),
        };
        let mut state = self.0.borrow_mut();
        state.authorize_mapping(job)?;
        let maps = &mut state.mappings;
        let lease = maps.records[&job.id].lease.as_ref().ok_or_else(stale)?;
        lease.deliver(&stream, write, maps.formal)?;
        if !write {
            maps.delivered(&job.id);
        }
        Ok(())
    }

    async fn publish_mapping(
        &self,
        job: &Job,
        session: &Session,
        scheme: &Scheme,
        object: &Object,
        payload: Value,
    ) -> Result<Meta> {
        let domain = self.domain(&job.domain)?;
        let offer = Offer::new()?;
        let deadline = self.0.borrow().mappings.records[&job.id].deadline;
        let mut ctx = context(
            session,
            scheme,
            &object.target,
            Some((&job.id, deadline.is_finite().then_some(deadline))),
        );
        if let Some(t) = &job.context_transfer {
            ctx.as_map_mut()
                .unwrap()
                .push((cb("mapping_transfer"), cb(t)));
        }
        let mut meta = keys(&[
            ("op", cb("map")),
            ("scheme_id", cb(&scheme.id)),
            ("provider_object_id", cb(&object.target)),
            ("invocation_id", cb(&job.id)),
            ("context", ctx),
            ("action", cb(&job.action)),
            ("capacity", cb(job.size)),
            ("offset", cb(job.offset)),
            ("data_offer", offer.metadata()),
        ]);
        if job.formal {
            meta.insert("protocol_version".into(), cb(1));
        }
        let budget = {
            let state = self.0.borrow();
            if state.mappings.formal {
                None
            } else if !job.accounted {
                Some(Duration::from_secs(2))
            } else {
                state
                    .mappings
                    .limits
                    .produce_seconds
                    .map(Duration::from_secs)
            }
        };
        let reply = domain
            .peer
            .request_with_handoff(
                meta,
                payload,
                budget,
                || self.0.borrow().authorize_mapping(job),
                Some((&job.stop, self.handoff(job, offer, Some(domain.pid), true))),
            )
            .await
            .and_then(|frame| frame.require_ok());
        match reply {
            Ok(frame) => Ok(frame.meta),
            Err(e) => {
                cancel_provider(domain, scheme, job);
                Err(job.fault.borrow().clone().unwrap_or(e))
            }
        }
    }

    pub(super) async fn produce_mapping(
        &self,
        job: &Job,
        session: &Session,
        payload: Value,
    ) -> Result<Meta> {
        self.reserve(job).await?;
        let (_, object, scheme) = self.0.borrow().target(session, &job.handle)?;
        let reply = self
            .publish_mapping(job, session, &scheme, &object, payload)
            .await;
        if !object.root && Rc::strong_count(&object) == 1 {
            let _ = self.close_object(&scheme, &object.target).await;
        }
        let mut state = self.0.borrow_mut();
        state.authorize_mapping(job)?;
        let reply = reply?;
        let protocol = || Fault::new("PROTOCOL_ERROR");
        let length = unsigned(field(&reply, "length")).map_err(|_| protocol())?;
        let eof = field(&reply, "eof").as_bool().ok_or_else(protocol)?;
        if length > job.size || (length == 0 && !eof) || (job.formal && !job.window && !eof) {
            return Err(protocol());
        }
        let offset = job.offset.checked_add(length).ok_or_else(super::invalid)?;
        let actual = field(&reply, "version");
        if job.window || job.formal {
            version(actual).map_err(|_| protocol())?;
        }
        if job
            .version
            .as_deref()
            .is_some_and(|v| Some(v) != actual.as_text())
        {
            return Err(stale());
        }
        let maps = &mut state.mappings;
        let record = maps.records.get_mut(&job.id).ok_or_else(stale)?;
        record.lease.as_ref().ok_or_else(stale)?.freeze()?;
        record.producing = false;
        maps.changed.notify_waiters();
        let offer = Offer::new()?;
        let mut result = keys(&[
            ("data_offer", offer.metadata()),
            ("length", cb(length)),
            ("eof", cb(eof)),
        ]);
        if job.accounted {
            result.insert("reference".into(), cb(&job.id));
            result.insert("version".into(), actual.clone());
        }
        if let Some(key) = &job.transfer {
            let transfer = maps.transfers.get_mut(key).ok_or_else(stale)?;
            transfer.receipt = Some((offset, eof, version(actual)?));
            result.insert("transfer".into(), cb(key));
            result.insert("offset".into(), cb(job.offset));
        }
        record.phase = Phase::Offering(Some(offer));
        record.deadline = record.deadline.min(monotonic() + 2.);
        Ok(result)
    }

    pub fn arm_mapping(&self, session: &Session, req: u64, reply: &Meta) -> Result<()> {
        let (job, offer, pid) = {
            let mut state = self.0.borrow_mut();
            let job = state
                .mappings
                .records
                .values()
                .find(|r| r.job.session == session.id && r.job.req == req && r.pending())
                .map(|r| r.job.clone())
                .ok_or_else(|| {
                    let code = field(reply, "reference")
                        .as_text()
                        .and_then(|id| state.mappings.reason(id));
                    Fault::new(code.unwrap_or("MAPPING_UNAVAILABLE"))
                })?;
            state.authorize_mapping(&job)?;
            let pid = session.domain.as_ref().map(|id| state.domains[id].pid);
            let Phase::Offering(offer) =
                &mut state.mappings.records.get_mut(&job.id).unwrap().phase
            else {
                return Err(stale());
            };
            (job, offer.take().ok_or_else(stale)?, pid)
        };
        let kernel = self.clone();
        tokio::task::spawn_local(async move {
            if let Err(e) = kernel.handoff(&job, offer, pid, false).await {
                kernel.0.borrow_mut().mappings.abort(&job.id, e);
            }
        });
        Ok(())
    }
}

impl Job {
    fn failure(&self) -> Fault {
        self.fault.borrow().clone().unwrap_or_else(stale)
    }
}

fn cancel_provider(domain: Rc<Domain>, scheme: &Scheme, job: &Job) {
    let meta = keys(&[
        ("op", cb("cancel")),
        ("scheme_id", cb(&scheme.id)),
        ("invocation_id", cb(&job.id)),
    ]);
    tokio::task::spawn_local(async move {
        let _ = domain
            .peer
            .request(meta, Value::Null, Some(Duration::from_millis(200)), || {
                Ok(())
            })
            .await;
    });
}
