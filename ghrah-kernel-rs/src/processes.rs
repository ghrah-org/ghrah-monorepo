use std::{
    cell::{Cell, RefCell},
    collections::BTreeMap,
    fs::File,
    io::{self, Read},
    os::{fd::AsRawFd, unix::net::UnixStream as StdStream},
    rc::Rc,
    time::Duration,
};

use serde_json::{Value, json};
use tokio::{net::UnixStream, process::Command, sync::Notify};

use super::{
    state::{Kernel, Session},
    wire::{Fault, Meta, Peer, Result},
};

pub struct Domain {
    pub id: String,
    service: String,
    pub kind: String,
    pub pid: u32,
    pub enrollment: String,
    pub peer: Rc<Peer>,
    pub schemes: RefCell<BTreeMap<String, String>>,
    pub registered: RefCell<Option<(String, ciborium::Value, Meta)>>,
    pub state: Cell<&'static str>,
    pub reaped: Cell<bool>,
    exit_code: Cell<Option<i32>>,
    expected: Cell<bool>,
    forced: Cell<bool>,
    spawn_key: String,
    entry_key: String,
    fixture: String,
    pub changed: Notify,
}

impl Domain {
    pub fn status(&self, inflight: usize) -> Value {
        json!({
            "domain_id": self.id, "service_key": self.service, "kind": self.kind, "pid": self.pid,
            "state": self.state.get(), "exit_code": self.exit_code.get(), "reaped": self.reaped.get(),
            "schemes": self.schemes.borrow().clone(), "expected_stop": self.expected.get(),
            "forced": self.forced.get(), "fixture": self.fixture, "spawn_key": self.spawn_key,
            "entry_key": self.entry_key, "inflight": inflight,
        })
    }

    pub fn check_live(&self) -> Result<()> {
        if self.reaped.get() || !matches!(self.state.get(), "ready" | "draining") {
            return Err(Fault::new("STALE_REFERENCE"));
        }
        Ok(())
    }
}

pub fn socket(stream: StdStream) -> io::Result<UnixStream> {
    stream.set_nonblocking(true)?;
    UnixStream::from_std(stream)
}

fn token() -> io::Result<String> {
    let mut bytes = [0; 16];
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

impl Kernel {
    pub fn domain(&self, id: &str) -> Result<Rc<Domain>> {
        self.0
            .borrow()
            .domains
            .get(id)
            .cloned()
            .ok_or_else(|| Fault::new("NOT_FOUND"))
    }

    pub fn inflight(&self, id: &str) -> usize {
        self.0
            .borrow()
            .calls
            .values()
            .filter(|call| call.scheme.domain.as_deref() == Some(id) && call.running.get())
            .count()
    }

    pub fn spawn_domain(&self, arguments: &Value) -> Result<Value> {
        fn argument<'a>(args: &'a Value, name: &str) -> Result<&'a str> {
            args[name]
                .as_str()
                .filter(|value| !value.is_empty())
                .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))
        }
        let args = arguments
            .as_object()
            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
        if args.keys().any(|key| {
            !matches!(
                key.as_str(),
                "service_key" | "kind" | "spawn_key" | "fixture" | "entry_key"
            )
        }) {
            return Err(Fault::new("INVALID_ARGUMENT"));
        }
        let kind = argument(arguments, "kind")?;
        let fixture = if args.contains_key("fixture") {
            argument(arguments, "fixture")?
        } else {
            "normal"
        };
        let entry = if arguments["entry_key"].is_null() {
            kind
        } else {
            argument(arguments, "entry_key")?
        };
        let service = argument(arguments, "service_key")?;
        let spawn_key = argument(arguments, "spawn_key")?;
        let index = (service.to_owned(), spawn_key.to_owned());

        let (id, launch) = {
            let mut state = self.0.borrow_mut();
            if state.stopping {
                return Err(Fault::new("PROVIDER_UNAVAILABLE"));
            }
            let launch = state
                .host
                .launches
                .iter()
                .find(|record| {
                    record.key == entry && record.kind == kind && record.variant == fixture
                })
                .cloned()
                .ok_or_else(|| Fault::new("ACCESS_DENIED"))?;
            if let Some(previous) = state.launches.get(&index) {
                let previous = state.domains[previous].clone();
                drop(state);
                if previous.kind != kind
                    || previous.entry_key != entry
                    || previous.fixture != fixture
                {
                    return Err(Fault::new("REGISTRATION_CONFLICT"));
                }
                if previous.reaped.get() {
                    return Err(Fault::new("DOMAIN_RETIRED"));
                }
                return Ok(previous.status(self.inflight(&previous.id)));
            }
            (state.id("domain"), launch)
        };
        let (provider, provider_child) = StdStream::pair().map_err(to_fault)?;
        let (caller, caller_child) = StdStream::pair().map_err(to_fault)?;
        let provider = socket(provider).map_err(to_fault)?;
        let caller = socket(caller).map_err(to_fault)?;
        let credential = token().map_err(to_fault)?;
        let enrollment = token().map_err(to_fault)?;
        let provider_fd = provider_child.as_raw_fd();
        let caller_fd = caller_child.as_raw_fd();
        let mut command = Command::new(&launch.executable);
        if let Some(module) = &launch.module {
            command.args(["-m", module]);
        }
        command
            .args(&launch.arguments)
            .envs(launch.environment)
            .args([
                "--provider-fd",
                &provider_fd.to_string(),
                "--caller-fd",
                &caller_fd.to_string(),
                "--credential",
                &credential,
                "--enrollment",
                &enrollment,
                "--config-json",
                &launch.configuration,
            ])
            .kill_on_drop(true);
        // 子进程预执行阶段只使用异步信号安全的 libc 调用。
        unsafe {
            command.pre_exec(move || {
                if libc::setsid() < 0
                    || libc::fcntl(provider_fd, libc::F_SETFD, 0) < 0
                    || libc::fcntl(caller_fd, libc::F_SETFD, 0) < 0
                {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let mut child = command.spawn().map_err(to_fault)?;
        drop((provider_child, caller_child));
        let pid = child
            .id()
            .ok_or_else(|| Fault::new("PROVIDER_UNAVAILABLE"))?;
        let kernel = self.clone();
        let disconnected = id.clone();
        let peer = Peer::create(provider, move || {
            if let Ok(domain) = kernel.domain(&disconnected) {
                if !domain.expected.get() && !domain.reaped.get() {
                    domain.state.set("failed");
                    kernel.supervision(json!({"type": "endpoint_failed", "domain_id": domain.id}));
                }
                kernel.0.borrow_mut().refresh_mappings();
                domain.changed.notify_waiters();
            }
        });
        let domain = Rc::new(Domain {
            id: id.clone(),
            service: service.into(),
            kind: kind.into(),
            pid,
            enrollment,
            peer,
            schemes: RefCell::new(BTreeMap::new()),
            registered: RefCell::new(None),
            state: Cell::new("starting"),
            reaped: Cell::new(false),
            exit_code: Cell::new(None),
            expected: Cell::new(false),
            forced: Cell::new(false),
            spawn_key: spawn_key.into(),
            entry_key: entry.into(),
            fixture: fixture.into(),
            changed: Notify::new(),
        });
        {
            let mut state = self.0.borrow_mut();
            state.domains.insert(id.clone(), domain.clone());
            state.launches.insert(index, id.clone());
        }
        let kernel = self.clone();
        let monitored = domain.clone();
        tokio::task::spawn_local(async move {
            use std::os::unix::process::ExitStatusExt;
            if let Ok(exit) = child.wait().await {
                monitored
                    .exit_code
                    .set(exit.code().or_else(|| exit.signal().map(|sig| -sig)));
                monitored.reaped.set(true);
                monitored.state.set(if monitored.expected.get() {
                    "stopped"
                } else {
                    "failed"
                });
                kernel.supervision(json!({
                    "type": "process_exited",
                    "domain": monitored.status(kernel.inflight(&monitored.id)),
                }));
                kernel.0.borrow_mut().refresh_mappings();
                monitored.changed.notify_waiters();
            }
        });
        let kernel = self.clone();
        tokio::task::spawn_local(async move {
            kernel
                .serve(caller, launch.binding, Some(id), false, credential)
                .await;
        });
        Ok(domain.status(0))
    }

    pub async fn kill_domain(&self, domain: Rc<Domain>, force: bool) -> Result<Value> {
        if !domain.reaped.get() {
            domain.expected.set(true);
            domain.state.set("stopping");
            let exit = domain.changed.notified();
            if force {
                domain.forced.set(true);
            }
            signal(
                domain.pid,
                if force { libc::SIGKILL } else { libc::SIGTERM },
            )?;
            let wait_for_exit = async {
                let mut changed = exit;
                while !domain.reaped.get() {
                    changed.await;
                    changed = domain.changed.notified();
                }
            };
            if tokio::time::timeout(Duration::from_millis(200), wait_for_exit)
                .await
                .is_err()
                && !domain.reaped.get()
            {
                let exit = domain.changed.notified();
                domain.forced.set(true);
                signal(domain.pid, libc::SIGKILL)?;
                tokio::time::timeout(Duration::from_secs(1), exit)
                    .await
                    .map_err(|_| Fault::new("WAIT_TIMEOUT"))?;
            }
        }
        Ok(domain.status(self.inflight(&domain.id)))
    }

    pub async fn builtin(
        &self,
        _session: &Session,
        scheme: &str,
        action: &str,
        arguments: Value,
    ) -> Result<(Value, &'static str)> {
        let mut effect = "PROVIDER_REPORTED_NO_EFFECT";
        let value = match (scheme, action) {
            ("kernel.sys", "stats") => self.0.borrow().stats(),
            ("kernel.sys", "info") => {
                json!({"kernel_pid": std::process::id(), "version": self.0.borrow().version})
            }
            ("kernel.time", "now") => json!({"monotonic": super::state::monotonic()}),
            ("kernel.proc", "spawn") => {
                effect = "PROVIDER_REPORTED_EFFECT";
                self.spawn_domain(&arguments)?
            }
            ("kernel.proc", "ack_policy") => {
                effect = "PROVIDER_REPORTED_EFFECT";
                self.acknowledge_policy(&arguments)?
            }
            ("kernel.proc", "snapshot") => {
                let state = self.0.borrow();
                let domains: Vec<_> = state
                    .domains
                    .values()
                    .map(|domain| domain.status(self.inflight(&domain.id)))
                    .collect();
                let policy = state
                    .policy
                    .values()
                    .filter(|record| record["status"] == "pending")
                    .collect::<Vec<_>>();
                json!({"domains": domains, "policy_requests": policy, "revision": state.fact_revision})
            }
            ("kernel.proc", "status" | "kill" | "drain" | "wait" | "retire") => {
                let id = arguments["domain"]
                    .as_str()
                    .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?;
                let domain = self.domain(id)?;
                match action {
                    "kill" => {
                        effect = "PROVIDER_REPORTED_EFFECT";
                        self.kill_domain(domain, false).await?
                    }
                    "retire" => {
                        effect = "PROVIDER_REPORTED_EFFECT";
                        domain.state.set("stopped");
                        domain.status(self.inflight(id))
                    }
                    "drain" => {
                        effect = "PROVIDER_REPORTED_EFFECT";
                        let budget = budget(&arguments, 50, 500)?;
                        if domain.state.get() == "ready" {
                            domain.state.set("draining");
                        }
                        let until = tokio::time::Instant::now() + budget;
                        while self.inflight(id) != 0 && tokio::time::Instant::now() < until {
                            tokio::time::sleep(Duration::from_millis(1)).await;
                        }
                        let mut value = domain.status(self.inflight(id));
                        value["drained"] = json!(self.inflight(id) == 0);
                        value
                    }
                    "wait" => {
                        let budget = budget(&arguments, 200, 1000)?;
                        if !domain.reaped.get() {
                            let _ = tokio::time::timeout(budget, domain.changed.notified()).await;
                        }
                        domain.status(self.inflight(id))
                    }
                    _ => domain.status(self.inflight(id)),
                }
            }
            _ => return Err(Fault::new("NOT_SUPPORTED")),
        };
        Ok((value, effect))
    }
}

fn budget(value: &Value, default: u64, max: u64) -> Result<Duration> {
    let budget = match value.get("timeout_ms") {
        None => default,
        Some(value) => value
            .as_u64()
            .filter(|x| *x <= max)
            .ok_or_else(|| Fault::new("INVALID_ARGUMENT"))?,
    };
    Ok(Duration::from_millis(budget))
}

fn to_fault(error: io::Error) -> Fault {
    Fault {
        code: "PROVIDER_UNAVAILABLE".into(),
        message: error.to_string(),
    }
}

fn signal(pid: u32, signal: i32) -> Result<()> {
    // 只向尚未回收的、由内核直接启动的 PID 发信号。
    if unsafe { libc::kill(pid as i32, signal) } < 0 {
        let error = io::Error::last_os_error();
        if error.raw_os_error() != Some(libc::ESRCH) {
            return Err(to_fault(error));
        }
    }
    Ok(())
}
