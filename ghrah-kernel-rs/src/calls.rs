use std::{
    cell::{Cell, RefCell},
    rc::Rc,
    time::Duration,
};

use ciborium::Value;
use ghrah_kernel_rs::rpc_payload::reference_error;
use tokio::{sync::Notify, time::timeout};

use super::{
    resources::context,
    state::{Kernel, Object, Scheme, Session, monotonic},
    wire::{Fault, Frame, Meta, Result, cb, field, keys, number, text},
};

pub struct Call {
    pub id: String,
    pub session: Rc<Session>,
    pub handle: String,
    pub scheme: Scheme,
    pub observed: Cell<bool>,
    pub running: Cell<bool>,
    pub object: std::rc::Weak<Object>,
    pub dispatched: Cell<bool>,
    needs_policy: Cell<bool>,
    terminal: RefCell<Option<Outcome>>,
    stop: Cell<Option<&'static str>>,
    interrupt: Notify,
    pub(super) changed: Notify,
}

type Delivery = (Value, &'static str, Option<Fault>);

struct Outcome {
    effect: &'static str,
    payload: Value,
    error: Option<Fault>,
    state: &'static str,
}

impl Call {
    pub fn finished(&self) -> bool {
        self.terminal.borrow().is_some()
    }

    pub fn interrupt(&self, reason: &'static str) -> bool {
        if self.finished() {
            return false;
        }
        if self.stop.get().is_none() {
            self.stop.set(Some(reason));
            self.needs_policy
                .set(reason == "TIMED_OUT" && self.dispatched.get());
            self.interrupt.notify_one();
        }
        true
    }

    fn outcome(&self, result: Result<Delivery>) -> Outcome {
        let (payload, effect, error) = match result {
            Ok(delivery) => delivery,
            Err(error) => (
                Value::Null,
                if self.dispatched.get() {
                    "UNKNOWN"
                } else {
                    "NOT_DISPATCHED"
                },
                Some(error),
            ),
        };
        let stop = self.stop.get();
        let state = stop.unwrap_or(if error.is_none() {
            "COMPLETED"
        } else {
            "FAILED"
        });
        Outcome {
            effect,
            payload,
            error: stop.map(Fault::new).or(error),
            state,
        }
    }
}

impl Kernel {
    pub fn invoke(&self, session: Rc<Session>, frame: Frame) -> Result<Meta> {
        let meta = &frame.meta;
        let handle = text(meta, "handle")?;
        let action = text(meta, "action")?.to_owned();
        let mut state = self.0.borrow_mut();
        let (reference, object, scheme) = state.target(&session, handle)?;
        if !reference.actions.contains(&action) {
            return Err(Fault::new("ACCESS_DENIED"));
        }
        if let Some(code) = reference_error(&frame, "request", None) {
            return Err(Fault::new(code));
        }
        if meta.contains_key("rpc_payload") {
            return Err(Fault::new("INVALID_ARGUMENT"));
        }
        let payload = frame.opaque_payload;
        let deadline = match field(meta, "deadline") {
            Value::Null => None,
            value => Some(
                number(value)
                    .filter(|x| x.is_finite())
                    .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?,
            ),
        };
        let quota_start = super::timing::stamp();
        if session.invocation_records.get() >= 64 {
            return Err(Fault::new("QUOTA_EXCEEDED"));
        }
        let quota_end = super::timing::stamp();
        let id = state.id("invocation");
        super::timing::mark(Some(&id), "quota_start", quota_start);
        super::timing::mark(Some(&id), "quota_end", quota_end);
        if let Some(domain) = scheme.domain.as_ref().filter(|_| deadline.is_some()) {
            if state.policy.len() >= 64 {
                return Err(Fault::new("QUOTA_EXCEEDED"));
            }
            state.policy.insert(
                id.clone(),
                serde_json::json!({
                    "invocation_id": id, "domain_id": domain, "status": "reserved"
                }),
            );
        }
        let call = Rc::new(Call {
            id: id.clone(),
            session,
            handle: handle.into(),
            scheme,
            observed: Cell::new(true),
            dispatched: Cell::new(false),
            needs_policy: Cell::new(false),
            terminal: RefCell::new(None),
            stop: Cell::new(None),
            interrupt: Notify::new(),
            changed: Notify::new(),
            running: Cell::new(true),
            object: Rc::downgrade(&object),
        });
        state.record_call(call.clone());
        drop(state);
        let kernel = self.clone();
        tokio::task::spawn_local(async move {
            kernel
                .run_call(call, object, action, payload, deadline, reference.expiry)
                .await;
        });
        Ok(keys(&[("invocation_id", cb(id))]))
    }

    async fn run_call(
        &self,
        call: Rc<Call>,
        object: Rc<Object>,
        action: String,
        payload: Value,
        deadline: Option<f64>,
        expiry: f64,
    ) {
        let execute = self.execute(&call, &object, &action, payload, deadline);
        tokio::pin!(execute);
        let clock = async {
            let limit = deadline.unwrap_or(f64::INFINITY).min(expiry);
            if !limit.is_finite() {
                std::future::pending::<()>().await;
            }
            let wait = (limit - monotonic()).clamp(0., 1e10);
            tokio::time::sleep(Duration::from_secs_f64(wait)).await;
            call.interrupt(if deadline == Some(limit) {
                "TIMED_OUT"
            } else {
                "REVOKED"
            });
        };
        let cancelled = tokio::select! {
            biased;
            _ = call.interrupt.notified() => true,
            _ = clock => true,
            result = &mut execute => {
                self.publish(&call, result);
                false
            }
        };
        if cancelled {
            let result = if call.dispatched.get() {
                self.notify_cancel(call.clone());
                match timeout(Duration::from_millis(50), &mut execute).await {
                    Ok(result) => result,
                    Err(_) => {
                        // 观察已结算，原调用仍持有对象直到迟到回复或端点关闭。
                        self.publish(&call, Err(Fault::new("UNKNOWN")));
                        execute.await
                    }
                }
            } else {
                Err(Fault::new(call.stop.get().unwrap_or("CANCELLED")))
            };
            if !call.finished() {
                self.publish(&call, result);
            }
        }
        if !object.root && Rc::strong_count(&object) == 1 {
            let _ = self.close_object(&call.scheme, &object.target).await;
        }
        call.running.set(false);
        if !call.observed.get() || !call.session.active.get() {
            self.0.borrow_mut().forget_call(&call.id);
        }
    }

    fn publish(&self, call: &Call, result: Result<Delivery>) {
        let outcome = call.outcome(result);
        let event = if call.needs_policy.get() {
            let mut state = self.0.borrow_mut();
            state.policy.get_mut(&call.id).map(|record| {
                record["status"] = serde_json::json!("pending");
                record["settlement_state"] = serde_json::json!(outcome.state);
                record["dispatch_fact"] = serde_json::json!("DISPATCHED");
                record["effect_evidence"] = serde_json::json!(outcome.effect);
                record["call_error"] = serde_json::json!(outcome.error);
                record["policy_action_required"] = serde_json::json!(true);
                let mut event = record.clone();
                event["type"] = serde_json::json!("policy_action_required");
                event
            })
        } else {
            self.0.borrow_mut().policy.remove(&call.id);
            None
        };
        super::timing::here(Some(&call.id), "settled");
        *call.terminal.borrow_mut() = Some(outcome);
        call.changed.notify_waiters();
        call.session.changed.notify_waiters();
        if let Some(event) = event {
            self.supervision(event);
        }
    }

    pub fn acknowledge_policy(&self, arguments: &serde_json::Value) -> Result<serde_json::Value> {
        let id = arguments["invocation_id"]
            .as_str()
            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
        let mut state = self.0.borrow_mut();
        let mut record = state
            .policy
            .get(id)
            .or_else(|| {
                state
                    .policy_acks
                    .iter()
                    .find(|record| record["invocation_id"] == id)
            })
            .filter(|record| record["status"] != "reserved")
            .cloned()
            .ok_or_else(|| Fault::new("NOT_FOUND"))?;
        if record["domain_id"] != arguments["domain_id"] {
            return Err(Fault::new("STALE_REFERENCE"));
        }
        let decision = arguments["decision"]
            .as_str()
            .filter(|value| matches!(*value, "keep" | "kill" | "stale"))
            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
        if record["status"] == "acked" {
            if record["decision"] != decision {
                return Err(Fault::new("REGISTRATION_CONFLICT"));
            }
            return Ok(record);
        }
        record["status"] = serde_json::json!("acked");
        record["decision"] = serde_json::json!(decision);
        state.policy.remove(id);
        if state.policy_acks.len() == 64 {
            state.policy_acks.pop_front();
        }
        state.policy_acks.push_back(record.clone());
        Ok(record)
    }

    async fn execute(
        &self,
        call: &Call,
        object: &Object,
        action: &str,
        payload: Value,
        deadline: Option<f64>,
    ) -> Result<Delivery> {
        super::timing::here(Some(&call.id), "object_wait_start");
        let _gate = object.gate.lock().await;
        super::timing::here(Some(&call.id), "object_acquired");
        let prepare = || {
            if self.0.borrow().stopping {
                return Err(Fault::new("SHUTDOWN"));
            }
            self.0.borrow().check(&call.handle)?;
            if let Some(reason) = call.stop.get() {
                return Err(Fault::new(reason));
            }
            if deadline.is_some_and(|limit| monotonic() >= limit) {
                call.interrupt("TIMED_OUT");
                return Err(Fault::new("TIMED_OUT"));
            }
            call.dispatched.set(true);
            Ok(())
        };
        if let Some(id) = &call.scheme.domain {
            let domain = self.domain(id)?;
            domain.check_live()?;
            let reply = domain
                .peer
                .request(
                    keys(&[
                        ("op", cb("invoke")),
                        ("scheme_id", cb(&call.scheme.id)),
                        ("provider_object_id", cb(&object.target)),
                        ("action", cb(action)),
                        (
                            "context",
                            context(
                                &call.session,
                                &call.scheme,
                                &object.target,
                                Some((&call.id, deadline)),
                            ),
                        ),
                        ("invocation_id", cb(&call.id)),
                    ]),
                    payload,
                    None,
                    || {
                        domain.check_live()?;
                        prepare()
                    },
                )
                .await?;
            let effect = match field(&reply.meta, "reported_effect").as_text() {
                Some("NO_EFFECT") => "PROVIDER_REPORTED_NO_EFFECT",
                Some("EFFECT_OCCURRED") => "PROVIDER_REPORTED_EFFECT",
                _ => "UNKNOWN",
            };
            if reply.meta.contains_key("rpc_result_error") {
                return Ok((Value::Null, effect, Some(Fault::new("PROTOCOL_ERROR"))));
            }
            if let Some(code) = reference_error(&reply, "result", None) {
                return Ok((Value::Null, effect, Some(Fault::new(code))));
            }
            Ok((reply.opaque_payload, effect, reply.error))
        } else {
            prepare()?;
            let payload = match payload {
                Value::Bytes(bytes) => {
                    serde_json::from_slice(&bytes).map_err(|_| Fault::new("INVALID_ARGUMENT"))?
                }
                Value::Null => serde_json::Value::Null,
                _ => return Err(Fault::new("INVALID_ARGUMENT")),
            };
            let (answer, effect) = self
                .builtin(&call.session, &call.scheme.name, action, payload)
                .await?;
            Ok((
                Value::Bytes(serde_json::to_vec(&answer).unwrap()),
                effect,
                None,
            ))
        }
    }

    fn notify_cancel(&self, call: Rc<Call>) {
        let Some(id) = &call.scheme.domain else {
            return;
        };
        let Ok(domain) = self.domain(id) else { return };
        tokio::task::spawn_local(async move {
            let _ = domain
                .peer
                .request(
                    keys(&[
                        ("op", cb("cancel")),
                        ("scheme_id", cb(&call.scheme.id)),
                        ("invocation_id", cb(&call.id)),
                    ]),
                    Value::Null,
                    Some(Duration::from_millis(200)),
                    || Ok(()),
                )
                .await;
        });
    }

    pub(super) fn call(&self, session: &Session, id: &str) -> Result<Rc<Call>> {
        self.0
            .borrow()
            .calls
            .get(id)
            .filter(|call| call.session.id == session.id && call.observed.get())
            .cloned()
            .ok_or_else(|| Fault::new("INVALID_INVOCATION"))
    }

    pub fn deliver(&self, session: &Session, id: &str) -> Result<(Meta, Value)> {
        let call = self.call(session, id)?;
        let state = self.0.borrow();
        let delivery = state.check(&call.handle).and_then(|_| {
            if let Some(domain) = &call.scheme.domain {
                state.domains[domain].check_live()?;
            }
            Ok(())
        });
        let outcome = call.terminal.borrow();
        let outcome = outcome.as_ref().ok_or_else(|| Fault::new("WAIT_TIMEOUT"))?;
        let payload = if delivery.is_ok() {
            outcome.payload.clone()
        } else {
            Value::Null
        };
        let status = delivery
            .err()
            .map_or_else(|| "DELIVERED".into(), |fault| fault.code);
        Ok((
            keys(&[
                ("invocation_id", cb(id)),
                ("settlement_state", cb(outcome.state)),
                (
                    "dispatch_fact",
                    cb(if call.dispatched.get() {
                        "DISPATCHED"
                    } else {
                        "NOT_DISPATCHED"
                    }),
                ),
                ("effect_evidence", cb(outcome.effect)),
                ("call_error", cb(&outcome.error)),
                ("delivery_status", cb(status)),
                ("policy_action_required", cb(call.needs_policy.get())),
            ]),
            payload,
        ))
    }

    pub fn cancel(&self, session: &Session, meta: &Meta) -> Result<Meta> {
        let call = self.call(session, text(meta, "invocation")?)?;
        Ok(keys(&[
            ("accepted", cb(call.interrupt("CANCELLED"))),
            ("terminal", cb(call.finished())),
        ]))
    }
}
