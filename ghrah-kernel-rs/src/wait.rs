//! 一次等待只消费首个已就绪的目标。调用结果可重读，事件队列独占。
use std::{cell::Cell, collections::HashSet, rc::Rc};

use ciborium::Value;
use serde_json::json;

use super::{
    calls::Call,
    state::{Kernel, Session},
    wire::{Fault, Meta, Result, cb, field, keys, millis, text},
};

enum Target {
    Invocation(Rc<Call>),
    System,
    Supervision,
}

#[derive(Default)]
struct Claims<'a>(Vec<&'a Cell<bool>>);

impl<'a> Claims<'a> {
    fn take(&mut self, queue: &'a Cell<bool>) -> Result<()> {
        if queue.replace(true) {
            return Err(Fault::new("BUSY"));
        }
        self.0.push(queue);
        Ok(())
    }
}

impl Drop for Claims<'_> {
    fn drop(&mut self) {
        for queue in &self.0 {
            queue.set(false);
        }
    }
}

#[derive(serde::Deserialize, serde::Serialize)]
struct Entry {
    kind: String,
    reference: String,
}

impl Target {
    fn ready(&self, session: &Session, kernel: &Kernel) -> Option<Meta> {
        let event = match self {
            Self::Invocation(call) => {
                return call
                    .finished()
                    .then(|| keys(&[("invocation_id", cb(&call.id))]));
            }
            Self::System => session.events.borrow_mut().pop_front()?,
            Self::Supervision if session.supervision_gap.replace(false) => {
                session.supervision.borrow_mut().clear();
                cb(json!({"type":"FACTS_GAP", "revision":kernel.0.borrow().fact_revision}))
            }
            Self::Supervision => cb(session.supervision.borrow_mut().pop_front()?),
        };
        Some(keys(&[("event", event)]))
    }
}

impl Kernel {
    fn resolve<'a>(
        &self,
        session: &'a Session,
        entry: &Entry,
        claims: &mut Claims<'a>,
    ) -> Result<Target> {
        match entry.kind.as_str() {
            "invocation" => Ok(Target::Invocation(self.call(session, &entry.reference)?)),
            "system" => {
                if text(&session.hello.borrow(), "system_events")? != entry.reference {
                    return Err(Fault::new("INVALID_HANDLE"));
                }
                claims.take(&session.system_waiting)?;
                Ok(Target::System)
            }
            "supervision" => {
                if !session.bootstrap
                    || text(&session.hello.borrow(), "supervision_events")? != entry.reference
                {
                    return Err(Fault::new("ACCESS_DENIED"));
                }
                claims.take(&session.supervision_waiting)?;
                Ok(Target::Supervision)
            }
            "subscription" | "timer" => Err(Fault::new("NOT_SUPPORTED")),
            _ => Err(Fault::new("INVALID_ARGUMENT")),
        }
    }

    pub async fn wait(&self, session: &Session, meta: &Meta) -> Result<Meta> {
        // 单项等待只监听自己的调用，避免每次结算都唤醒同会话全部单项等待者。
        if let Some(id) = meta.get("invocation") {
            let call = self.call(session, text(meta, "invocation")?)?;
            let budget = millis(meta, "timeout_ms", 2000, 3000)?;
            if !call.finished() {
                if budget.is_zero() {
                    return Err(Fault::new("WAIT_TIMEOUT"));
                }
                tokio::time::timeout(budget, call.changed.notified())
                    .await
                    .map_err(|_| Fault::new("WAIT_TIMEOUT"))?;
            }
            return Ok(keys(&[("invocation_id", id.clone())]));
        }

        let entries: Vec<Entry> = match field(meta, "targets") {
            Value::Null => vec![Entry {
                kind: "system".into(),
                reference: text(meta, "system_events")?.into(),
            }],
            value @ Value::Array(items)
                if (1..=8).contains(&items.len()) && items.iter().all(Value::is_map) =>
            {
                value
                    .deserialized()
                    .map_err(|_| Fault::new("INVALID_ARGUMENT"))?
            }
            _ => return Err(Fault::new("INVALID_ARGUMENT")),
        };
        let mut claims = Claims::default();
        let mut targets = Vec::with_capacity(entries.len());
        let mut seen = HashSet::new();
        for entry in &entries {
            if !seen.insert(&entry.reference) {
                return Err(Fault::new("INVALID_ARGUMENT"));
            }
            targets.push((entry, self.resolve(session, entry, &mut claims)?));
        }
        let budget = millis(meta, "timeout_ms", 2000, 3000)?;
        tokio::time::timeout(budget, async {
            loop {
                let changed = session.changed.notified();
                for (entry, target) in &targets {
                    if let Some(mut reply) = target.ready(session, self) {
                        reply.insert("target".into(), cb(entry));
                        return Ok(reply);
                    }
                }
                if !session.active.get() || self.0.borrow().stopping {
                    return Err(Fault::new("SHUTTING_DOWN"));
                }
                if budget.is_zero() {
                    return Err(Fault::new("WAIT_TIMEOUT"));
                }
                changed.await;
            }
        })
        .await
        .map_err(|_| Fault::new("WAIT_TIMEOUT"))?
    }
}
