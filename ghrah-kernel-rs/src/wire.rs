use std::{
    cell::{Cell, RefCell},
    collections::HashMap,
    io,
    rc::Rc,
    time::Duration,
};

use ciborium::Value;
use serde::Serialize;
use tokio::{
    io::AsyncWriteExt,
    net::unix::{OwnedReadHalf, OwnedWriteHalf},
    sync::{Mutex, Semaphore, oneshot},
};

#[cfg(feature = "timing")]
use super::timing::mark;
use super::timing::{here, stamp};

use ghrah_kernel_rs::framing::encode;
pub use ghrah_kernel_rs::framing::{Fault, Frame, Meta, Result, read_with_clock};

pub fn cb(value: impl Serialize) -> Value {
    Value::serialized(&value).expect("internal CBOR value")
}

pub fn keys(values: &[(&str, Value)]) -> Meta {
    values
        .iter()
        .map(|(key, value)| ((*key).into(), value.clone()))
        .collect()
}

pub fn field<'a>(meta: &'a Meta, key: &str) -> &'a Value {
    meta.get(key).unwrap_or(&Value::Null)
}

pub fn text<'a>(meta: &'a Meta, key: &str) -> Result<&'a str> {
    field(meta, key)
        .as_text()
        .filter(|x| !x.is_empty())
        .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))
}

pub fn number(value: &Value) -> Option<f64> {
    value
        .as_float()
        .or_else(|| value.as_integer().map(|n| i128::from(n) as f64))
}

pub fn millis(meta: &Meta, key: &str, default: u64, max: u64) -> Result<Duration> {
    let count = match meta.get(key) {
        None => default,
        Some(value) => value
            .as_integer()
            .and_then(|x| u64::try_from(x).ok())
            .filter(|x| *x <= max)
            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?,
    };
    Ok(Duration::from_millis(count))
}

pub async fn read(reader: &mut OwnedReadHalf) -> io::Result<(Frame, u64, u64)> {
    read_with_clock(reader, stamp).await
}

#[derive(Clone, Copy)]
pub enum WriteTrace<'a> {
    Provider(&'a str),
    Wait(&'a str),
    InvokeReply(&'a str),
}

impl WriteTrace<'_> {
    fn mark(self, provider: &'static str, wait: &'static str) {
        match self {
            Self::Provider(id) => here(Some(id), provider),
            Self::Wait(id) => here(Some(id), wait),
            Self::InvokeReply(id) => match wait {
                "wait_write_start" => here(Some(id), "invoke_reply_write_start"),
                "wait_write_end" => here(Some(id), "invoke_reply_write_end"),
                _ => {}
            },
        }
    }
}

pub struct Sender<W = OwnedWriteHalf> {
    writer: Mutex<W>,
    slots: Semaphore,
}

impl<W: tokio::io::AsyncWrite + Unpin> Sender<W> {
    pub fn new(writer: W) -> Self {
        Self {
            writer: Mutex::new(writer),
            slots: Semaphore::new(16),
        }
    }

    pub async fn send(&self, prepare: impl FnOnce() -> Result<Frame>) -> Result<()> {
        self.send_traced(prepare, None).await
    }

    pub async fn send_traced(
        &self,
        prepare: impl FnOnce() -> Result<Frame>,
        trace: Option<WriteTrace<'_>>,
    ) -> Result<()> {
        self.send_with_commit(prepare, || Ok(()), trace).await
    }

    async fn send_with_commit(
        &self,
        prepare: impl FnOnce() -> Result<Frame>,
        commit: impl FnOnce() -> Result<()>,
        trace: Option<WriteTrace<'_>>,
    ) -> Result<()> {
        if let Some(trace) = trace {
            trace.mark("provider_send_start", "wait_send_start");
        }
        let _outstanding = self
            .slots
            .acquire()
            .await
            .map_err(|_| Fault::new("PROVIDER_UNAVAILABLE"))?;
        let mut writer = self.writer.lock().await;
        let frame = prepare()?;
        if let Some(trace) = trace {
            trace.mark("provider_encode_start", "wait_encode_start");
        }
        let bytes = if frame.kind == "response" && frame.meta.contains_key("delivery_status") {
            ghrah_kernel_rs::rpc_payload::encode_wait(frame)
        } else {
            encode(&frame)
        };
        if let Some(trace) = trace {
            trace.mark("provider_encode_end", "wait_encode_end");
        }
        let bytes = bytes?;
        commit()?;
        if let Some(trace) = trace {
            trace.mark("provider_write_start", "wait_write_start");
        }
        writer
            .write_all(&bytes)
            .await
            .map_err(|_| Fault::new("PROVIDER_UNAVAILABLE"))?;
        if let Some(trace) = trace {
            trace.mark("provider_write_end", "wait_write_end");
        }
        Ok(())
    }
}

pub struct Peer {
    sender: Sender,
    next: Cell<u64>,
    slots: Semaphore,
    pending: RefCell<HashMap<u64, oneshot::Sender<Frame>>>,
    disconnected: Cell<bool>,
    #[cfg(feature = "timing")]
    trace_calls: RefCell<HashMap<u64, String>>,
}

impl Peer {
    pub fn create(
        socket: tokio::net::UnixStream,
        on_disconnect: impl FnOnce() + 'static,
    ) -> Rc<Self> {
        let (mut reader, writer) = socket.into_split();
        let peer = Rc::new(Self {
            sender: Sender::new(writer),
            next: Cell::new(0),
            slots: Semaphore::new(16),
            pending: RefCell::new(HashMap::new()),
            disconnected: Cell::new(false),
            #[cfg(feature = "timing")]
            trace_calls: RefCell::new(HashMap::new()),
        });
        let current = Rc::clone(&peer);
        tokio::task::spawn_local(async move {
            while let Ok((frame, _received, _decoded)) = read(&mut reader).await {
                match frame.kind.as_str() {
                    "response" => {
                        #[cfg(feature = "timing")]
                        if let Some(id) = current.trace_calls.borrow_mut().remove(&frame.req_id) {
                            mark(Some(&id), "provider_read", _received);
                            mark(Some(&id), "provider_decoded", _decoded);
                        }
                        if let Some(waiter) = current.pending.borrow_mut().remove(&frame.req_id) {
                            let _ = waiter.send(frame);
                        }
                    }
                    "event" => continue,
                    _ => break,
                }
            }
            current.disconnected.set(true);
            current.pending.borrow_mut().clear();
            on_disconnect();
        });
        peer
    }

    pub async fn request(
        &self,
        meta: Meta,
        payload: Value,
        budget: Option<Duration>,
        prepare: impl FnOnce() -> Result<()>,
    ) -> Result<Frame> {
        self.request_with_handoff::<std::future::Ready<Result<()>>>(
            meta, payload, budget, prepare, None,
        )
        .await
    }

    pub async fn request_with_handoff<F: Future<Output = Result<()>>>(
        &self,
        meta: Meta,
        payload: Value,
        budget: Option<Duration>,
        prepare: impl FnOnce() -> Result<()>,
        handoff: Option<(&tokio::sync::Notify, F)>,
    ) -> Result<Frame> {
        let trace_id = if cfg!(feature = "timing") && field(&meta, "op").as_text() == Some("invoke")
        {
            text(&meta, "invocation_id").ok().map(str::to_owned)
        } else {
            None
        };
        here(trace_id.as_deref(), "provider_queue_start");
        let _slot = if let Some((stop, _)) = &handoff {
            tokio::select! {
                permit = self.slots.acquire() => permit,
                _ = stop.notified() => return Err(Fault::new("CANCELLED")),
            }
        } else {
            self.slots.acquire().await
        }
        .map_err(|_| Fault::new("PROVIDER_UNAVAILABLE"))?;
        here(trace_id.as_deref(), "provider_slot");
        if self.disconnected.get() {
            return Err(Fault::new("PROVIDER_UNAVAILABLE"));
        }
        let (reply, mut result) = oneshot::channel();
        let id = self.next.get() + 1;
        self.next.set(id);
        self.pending.borrow_mut().insert(id, reply);
        #[cfg(feature = "timing")]
        if let Some(call) = &trace_id {
            self.trace_calls.borrow_mut().insert(id, call.clone());
        }
        struct Pending<'a>(&'a Peer, u64);
        impl Drop for Pending<'_> {
            fn drop(&mut self) {
                self.0.pending.borrow_mut().remove(&self.1);
                #[cfg(feature = "timing")]
                self.0.trace_calls.borrow_mut().remove(&self.1);
            }
        }
        let _pending = Pending(self, id);
        self.sender
            .send_with_commit(
                || Ok(Frame::new("request", id, meta, payload)),
                prepare,
                trace_id.as_deref().map(WriteTrace::Provider),
            )
            .await?;
        // 控制帧必须完整写完，才允许取消等待或开始描述符交接。
        let receive = async {
            if let Some((stop, give)) = handoff {
            // 等待写锁时发生的撤销由 prepare 复核，写入期间的撤销由交接前复核捕获。
            let signal = stop.notified();
            tokio::pin!(signal);
            tokio::select! {
                _ = &mut signal => return Err(Fault::new("CANCELLED")),
                delivered = give => delivered?,
                early = &mut result => {
                    let reply = early.map_err(|_| Fault::new("PROVIDER_UNAVAILABLE"))?;
                    return Err(reply.error.unwrap_or_else(|| Fault::new("MAPPING_UNAVAILABLE")));
                }
            }
            tokio::select! {
                response = result => response,
                _ = signal => return Err(Fault::new("CANCELLED")),
            }
        } else {
            result.await
        }
        .map_err(|_| Fault::new("PROVIDER_UNAVAILABLE"))
        };
        if let Some(budget) = budget {
            tokio::time::timeout(budget, receive)
                .await
                .map_err(|_| Fault::new("RPC_TIMEOUT"))?
        } else {
            receive.await
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::linux::{
        config::{Binding, Host},
        state::Kernel,
    };
    use serde_json::json;

    #[tokio::test(flavor = "current_thread")]
    async fn revoke_while_wait_reply_is_queued() {
        tokio::task::LocalSet::new()
            .run_until(async {
                let host = Host {
                    callers: HashMap::new(),
                    identities: json!({}),
                    launches: vec![],
                };
                let kernel = Kernel::new(host, "test".into()).unwrap();
                let session = kernel
                    .admit(
                        Binding {
                            principal: "caller".into(),
                            resolution_scope: None,
                            diagnostics: false,
                        },
                        None,
                        false,
                        false,
                        &Meta::new(),
                    )
                    .unwrap();
                let handle = field(&session.hello.borrow(), "sys_handle").clone();
                let invoke = keys(&[("handle", handle.clone()), ("action", cb("info"))]);
                let reply = kernel
                    .invoke(
                        session.clone(),
                        Frame::new("request", 1, invoke, Value::Null),
                    )
                    .unwrap();
                let id = text(&reply, "invocation_id").unwrap();
                let target = json!({"kind":"invocation","reference":id});
                let meta = keys(&[("op", cb("wait")), ("targets", cb([&target]))]);
                kernel.wait(&session, &meta).await.unwrap();
                assert!(matches!(
                    kernel.deliver(&session, id).unwrap().1,
                    Value::Bytes(_)
                ));

                let (tx, mut rx) = tokio::io::duplex(1024);
                let writer = Sender::new(tx);
                let lock = writer.writer.lock().await;
                let wait = Frame::new("request", 2, meta, Value::Null);
                let sending = kernel.respond(&session, &writer, wait, ("wait", 0, 0));
                tokio::pin!(sending);
                // 先让回执走到写锁处，再撤权。无需用固定延时猜测任务顺序。
                tokio::select! {
                    biased;
                    result = &mut sending => panic!("写锁尚未释放 {result:?}"),
                    _ = std::future::ready(()) => {}
                }
                let selector = keys(&[("type", cb("handle")), ("handle", handle)]);
                kernel
                    .revoke(&session, &keys(&[("selector", cb(selector))]))
                    .unwrap();
                drop(lock);
                sending.await.unwrap();
                let (outgoing, _, _) = read_with_clock(&mut rx, || 0).await.unwrap();
                assert_eq!(outgoing.opaque_payload, Value::Null);
                assert_eq!(field(&outgoing.meta, "target"), &cb(target));
                assert_eq!(text(&outgoing.meta, "delivery_status").unwrap(), "REVOKED");
                assert_eq!(
                    text(&outgoing.meta, "settlement_state").unwrap(),
                    "COMPLETED"
                );
            })
            .await;
    }
}
