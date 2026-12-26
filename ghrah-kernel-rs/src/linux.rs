#[path = "calls.rs"]
mod calls;
#[path = "config.rs"]
mod config;
#[path = "mappings/mod.rs"]
mod mappings;
#[path = "processes.rs"]
mod processes;
#[path = "resources.rs"]
mod resources;
#[path = "state.rs"]
mod state;
#[path = "timing.rs"]
mod timing;
#[path = "wait.rs"]
mod wait;
#[path = "wire.rs"]
mod wire;

use std::{
    collections::HashMap,
    error::Error,
    fs,
    os::{fd::FromRawFd, unix::net::UnixStream as StdStream},
    rc::Rc,
    time::Duration,
};

use ciborium::Value;
use serde_json::json;
use tokio::{
    net::UnixStream,
    task::{JoinSet, LocalSet},
};

use self::{
    config::{Binding, Host},
    processes::socket,
    state::{Kernel, Session},
    wire::{Fault, Frame, Meta, Result, Sender, WriteTrace, cb, field, millis, text},
};

impl Kernel {
    pub async fn serve(
        &self,
        stream: UnixStream,
        binding: Binding,
        domain: Option<String>,
        bootstrap: bool,
        credential: String,
    ) {
        let (mut reader, writer) = stream.into_split();
        let writer = Rc::new(Sender::new(writer));
        let mut current: Option<Rc<Session>> = None;
        let mut last = 0;
        let mut pending = JoinSet::new();
        loop {
            while pending.try_join_next().is_some() {}
            let (frame, received, decoded) = match wire::read(&mut reader).await {
                Ok((frame, received, decoded)) if frame.kind == "request" => {
                    (frame, received, decoded)
                }
                _ => break,
            };
            let id = frame.req_id;
            let operation = field(&frame.meta, "op").as_text().unwrap_or("").to_owned();
            let session = if id <= last {
                Err(Fault::new("REQUEST_REPLAYED"))
            } else if operation == "hello" && current.is_none() {
                last = id;
                let root = match frame.meta.get("requires_ns_root") {
                    Some(value) => value.as_bool(),
                    None => Some(true),
                };
                if text(&frame.meta, "credential").ok() != Some(&credential) {
                    Err(Fault::new("ACCESS_DENIED"))
                } else if ["accept_transfers", "accept_channels"].iter().any(|key| {
                    frame
                        .meta
                        .get(*key)
                        .is_some_and(|value| value.as_bool().is_none())
                }) || root.is_none()
                {
                    break;
                } else {
                    self.admit(
                        binding.clone(),
                        domain.clone(),
                        bootstrap,
                        root.unwrap(),
                        &frame.meta,
                    )
                    .inspect(|session| {
                        current = Some(session.clone());
                    })
                }
            } else {
                last = id;
                current
                    .as_ref()
                    .cloned()
                    .ok_or_else(|| Fault::new("SESSION_REQUIRED"))
            };
            let kernel = self.clone();
            let writer = writer.clone();
            pending.spawn_local(async move {
                let output = match session {
                    Ok(session) => {
                        kernel
                            .respond(&session, &writer, frame, (&operation, received, decoded))
                            .await
                    }
                    Err(fault) => writer.send(|| Ok(Frame::reply(id, Err(fault)))).await,
                };
                if let Err(fault) = output
                    && fault.code == "MESSAGE_TOO_LARGE"
                {
                    let _ = writer.send(|| Ok(Frame::reply(id, Err(fault)))).await;
                }
            });
        }
        if let Some(session) = current {
            session.active.set(false);
            self.0.borrow_mut().refresh_mappings();
            session.changed.notify_waiters();
            // 允许已经进入 Provider 的 open 在返回时检查会话失活并清理。
            // 其余请求在会话关闭后无法提交新的调用。
            let _ = tokio::time::timeout(Duration::from_millis(2150), async {
                while pending.join_next().await.is_some() {}
            })
            .await;
            pending.abort_all();
            self.disconnect(&session).await;
        }
        if bootstrap {
            let notify = self.0.borrow().exit.clone();
            notify.notify_one();
        }
    }

    async fn disconnect(&self, session: &Session) {
        session.active.set(false);
        session.changed.notify_waiters();
        let handles: Vec<_> = session.handles.borrow().iter().cloned().collect();
        for handle in handles {
            let _ = self.close(session, &handle).await;
        }
        let mut state = self.0.borrow_mut();
        let released: Vec<_> = state
            .calls
            .values()
            .filter(|call| call.session.id == session.id)
            .filter_map(|call| {
                call.observed.set(false);
                (!call.running.get()).then(|| call.id.clone())
            })
            .collect();
        for id in released {
            state.forget_call(&id);
        }
    }

    async fn respond(
        &self,
        session: &Rc<Session>,
        writer: &Sender<impl tokio::io::AsyncWrite + Unpin>,
        frame: Frame,
        (operation, received, decoded): (&str, u64, u64),
    ) -> Result<()> {
        let entered = timing::stamp();
        let id = frame.req_id;
        let output = self.dispatch(session, frame, operation).await;
        let shutting_down = operation == "shutdown" && output.is_ok();
        let waiting = if cfg!(feature = "timing") && operation == "wait" {
            output
                .as_ref()
                .ok()
                .and_then(|reply| text(reply, "invocation_id").ok())
                .map(str::to_owned)
        } else {
            None
        };
        let waiting = waiting.as_deref();
        timing::mark(waiting, "wait_read", received);
        timing::mark(waiting, "wait_decoded", decoded);
        let invoking = if cfg!(feature = "caller-timing") && operation == "invoke" {
            output
                .as_ref()
                .ok()
                .and_then(|answer| text(answer, "invocation_id").ok())
                .map(str::to_owned)
        } else {
            None
        };
        if cfg!(feature = "timing")
            && operation == "invoke"
            && let Ok(answer) = &output
        {
            let call = text(answer, "invocation_id").ok();
            timing::mark(call, "invoke_read", received);
            timing::mark(call, "invoke_decoded", decoded);
            timing::mark(call, "invoke_entered", entered);
        }
        let sent = writer
            .send_traced(
                || {
                    let result = output.and_then(|mut reply| {
                        // 等到写锁可用才复核调用归属与交付资格。
                        if operation == "wait" && reply.contains_key("invocation_id") {
                            let (mut facts, body) =
                                self.deliver(session, text(&reply, "invocation_id")?)?;
                            if let Some(target) = reply.remove("target") {
                                facts.insert("target".into(), target);
                            }
                            return Ok((facts, body));
                        }
                        if matches!(operation, "map" | "shared_mapping")
                            && reply.contains_key("data_offer")
                        {
                            self.arm_mapping(session, id, &reply)?;
                        }
                        Ok((reply, Value::Null))
                    });
                    Ok(Frame::reply(id, result))
                },
                waiting
                    .map(WriteTrace::Wait)
                    .or_else(|| invoking.as_deref().map(WriteTrace::InvokeReply)),
            )
            .await;
        if sent.is_err() && matches!(operation, "map" | "shared_mapping") {
            self.0.borrow_mut().mappings.cancel(&session.id, id);
        }
        if shutting_down {
            self.0.borrow().exit.notify_one();
        }
        sent
    }

    async fn dispatch(&self, session: &Rc<Session>, frame: Frame, op: &str) -> Result<Meta> {
        let meta = &frame.meta;
        if !session.active.get() {
            return Err(Fault::new("SESSION_REQUIRED"));
        }
        if matches!(op, "map" | "shared_mapping") {
            return self.mapping(session, frame).await;
        }
        if self.0.borrow().stopping && !matches!(op, "shutdown" | "wait" | "close" | "cancel") {
            return Err(Fault::new("SHUTTING_DOWN"));
        }
        match op {
            "hello" => Ok(session.hello.borrow().clone()),
            "register" => self.register(session, meta).await,
            "open" => self.open(session, meta).await,
            "dup" => self.dup(session, meta),
            "invoke" => self.invoke(session.clone(), frame),
            "wait" => self.wait(session, meta).await,
            "close" => self.close(session, text(meta, "reference")?).await,
            "cancel" => self.cancel(session, meta),
            "revoke" => self.revoke(session, meta),
            "shutdown" => {
                if !session.bootstrap
                    || field(meta, "admin_cap") != field(&session.hello.borrow(), "proc_handle")
                {
                    return Err(Fault::new("ACCESS_DENIED"));
                }
                let mode = match meta.get("mode") {
                    None => "drain",
                    Some(value) => value
                        .as_text()
                        .filter(|x| matches!(*x, "now" | "drain"))
                        .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?,
                };
                let budget = millis(meta, "drain_timeout_ms", 500, 1000)?;
                let mut order = Vec::new();
                if let Some(values) = meta.get("domain_order") {
                    for item in values
                        .as_array()
                        .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?
                    {
                        let id = item
                            .as_text()
                            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
                        if order.contains(&id) {
                            return Err(Fault::new("INVALID_ARGUMENT"));
                        }
                        self.domain(id)?;
                        order.push(id);
                    }
                }
                let report = self.shutdown(mode, budget, &order).await?;
                cb(report)
                    .deserialized()
                    .map_err(|_| Fault::new("INTERNAL_ERROR"))
            }
            _ => Err(Fault::new("NOT_SUPPORTED")),
        }
    }

    async fn shutdown(
        &self,
        mode: &str,
        budget: Duration,
        order: &[&str],
    ) -> Result<serde_json::Value> {
        {
            let mut state = self.0.borrow_mut();
            if let Some(report) = &state.shutdown_report {
                return Ok(report.clone());
            }
            if state.stopping {
                return Err(Fault::new("SHUTDOWN_CONFLICT"));
            }
            state.stopping = true;
            for session in state.sessions.values() {
                session.changed.notify_waiters();
            }
            state.mappings.disable(if mode == "drain" {
                budget.as_millis() as u64
            } else {
                0
            });
            for call in state.calls.values() {
                if mode == "now" || !call.dispatched.get() {
                    call.interrupt("SHUTDOWN");
                }
            }
        }
        let mut drained = true;
        if mode == "drain" {
            let until = tokio::time::Instant::now() + budget;
            loop {
                let waiting = {
                    let mut state = self.0.borrow_mut();
                    state.refresh_mappings();
                    drained = !state.calls.values().any(|call| call.running.get());
                    !drained || state.mappings.state == "draining"
                };
                if !waiting || tokio::time::Instant::now() >= until {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(1)).await;
            }
        }
        {
            let mut state = self.0.borrow_mut();
            state.mappings.disable(0);
            for domain in state.domains.values() {
                if matches!(domain.state.get(), "ready" | "starting") {
                    domain.state.set("draining");
                }
            }
            for call in state.calls.values() {
                call.interrupt("SHUTDOWN");
            }
        }
        let mut domains = order
            .iter()
            .map(|id| self.domain(id))
            .collect::<Result<Vec<_>>>()?;
        domains.extend(
            self.0
                .borrow()
                .domains
                .values()
                .filter(|domain| !order.contains(&domain.id.as_str()))
                .cloned(),
        );
        let mut unfinished = Vec::new();
        for domain in &domains {
            if let Err(error) = self.kill_domain(domain.clone(), mode == "now").await {
                unfinished.push(json!({"domain_id": domain.id, "error": error.code}));
            }
        }
        let sessions: Vec<_> = self.0.borrow().sessions.values().cloned().collect();
        for session in sessions {
            self.disconnect(&session).await;
        }
        let mapping = {
            let mut state = self.0.borrow_mut();
            state.refresh_mappings();
            state.mappings.status()
        };
        let reaped = domains.iter().all(|domain| domain.reaped.get());
        let report = json!({
            "clean": unfinished.is_empty() && reaped && mapping["reserved_bytes"]==0,
            "shared_mapping":mapping, "children_reaped":reaped,
            "version": self.0.borrow().version, "mode": mode, "drained": drained,
            "domains": domains.iter().map(|domain| domain.status(self.inflight(&domain.id))).collect::<Vec<_>>(),
            "unfinished": unfinished, "stats": self.0.borrow().stats(),
        });
        self.0.borrow_mut().shutdown_report = Some(report.clone());
        Ok(report)
    }
}

async fn run() -> std::result::Result<(), Box<dyn Error>> {
    let mut args = std::env::args().skip(1);
    if args.next().as_deref() != Some("_kernel") {
        return Err("expected _kernel".into());
    }
    let mut options = HashMap::new();
    while let Some(key) = args.next() {
        let (key, value) = if let Some((name, value)) = key.split_once('=') {
            (name.to_owned(), value.to_owned())
        } else {
            (key, args.next().ok_or("missing CLI value")?)
        };
        if options.insert(key, value).is_some() {
            return Err("duplicate CLI option".into());
        }
    }
    let mut host: Host =
        serde_json::from_slice(&fs::read(options.get("--config").ok_or("config")?)?)?;
    host.validate()?;
    let report = options.remove("--report").ok_or("report")?;
    options.remove("--config");
    let version = options.remove("--distribution-version").unwrap_or_default();
    let mut endpoints = Vec::new();
    for (name, bootstrap) in [("control", true), ("observer", false), ("peer", false)] {
        let fd = options.remove(&format!("--{name}-fd"));
        let token = options.remove(&format!("--{name}-token"));
        match (fd, token, host.callers.get(name)) {
            (None, None, None) => continue,
            (Some(fd), Some(token), Some(binding)) if !token.is_empty() => {
                let fd = fd.parse::<i32>()?;
                if fd < 3 || endpoints.iter().any(|(used, _, _, _)| *used == fd) {
                    return Err("invalid inherited FD".into());
                }
                // 验证 FD 是继承来的 Unix 流套接字，再建立唯一 Rust 所有者。
                validate_fd(fd)?;
                endpoints.push((fd, token, binding.clone(), bootstrap));
            }
            _ => return Err("incomplete inherited endpoint".into()),
        }
    }
    if !options.is_empty() {
        return Err("unknown CLI option".into());
    }
    let kernel = Kernel::new(host, version).map_err(|e| e.message)?;
    let maintenance = kernel.clone();
    tokio::task::spawn_local(async move {
        maintenance.maintain_mappings().await;
    });
    let stopped = kernel.0.borrow().exit.clone();
    for (fd, token, binding, bootstrap) in endpoints {
        let stream = socket(unsafe { StdStream::from_raw_fd(fd) })?;
        let kernel = kernel.clone();
        tokio::task::spawn_local(async move {
            kernel.serve(stream, binding, None, bootstrap, token).await;
        });
    }
    stopped.notified().await;
    if kernel.0.borrow().shutdown_report.is_none() {
        kernel
            .shutdown("now", Duration::ZERO, &[])
            .await
            .map_err(|fault| fault.code)?;
    }
    let state = kernel.0.borrow();
    let response = json!({
        "stats": state.stats(), "shutdown": state.shutdown_report, "errors": [],
        "domains": state.domains.values().map(|domain| domain.status(0)).collect::<Vec<_>>(),
    });
    fs::write(report, serde_json::to_vec_pretty(&response)?)?;
    #[cfg(feature = "timing")]
    timing::write()?;
    Ok(())
}

fn validate_fd(fd: i32) -> std::io::Result<()> {
    for (option, expected) in [
        (libc::SO_TYPE, libc::SOCK_STREAM),
        (libc::SO_DOMAIN, libc::AF_UNIX),
    ] {
        let mut value = 0i32;
        let mut size = std::mem::size_of_val(&value) as libc::socklen_t;
        let result = unsafe {
            libc::getsockopt(
                fd,
                libc::SOL_SOCKET,
                option,
                (&mut value as *mut i32).cast(),
                &mut size,
            )
        };
        if result < 0 {
            return Err(std::io::Error::last_os_error());
        }
        if value != expected {
            return Err(std::io::Error::other("unexpected inherited socket type"));
        }
    }
    if unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
pub async fn start() -> std::result::Result<(), Box<dyn Error>> {
    LocalSet::new().run_until(run()).await
}
