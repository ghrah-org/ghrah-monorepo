// SPDX-License-Identifier: Apache-2.0
mod connection;

use connection::Connection;
use std::{
    env,
    io::Read,
    path::PathBuf,
    process::{Command, Stdio},
    sync::{Arc, Mutex, mpsc},
    thread,
    time::{Duration, Instant},
};
use tauri::{
    Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent,
    menu::{MenuBuilder, SubmenuBuilder},
    webview::{NewWindowResponse, PageLoadEvent},
};

enum Source {
    Installed { name: String, tool: PathBuf },
    Bundled(PathBuf, String),
}

impl Source {
    fn arguments() -> Result<Self, String> {
        let args: Vec<_> = env::args().skip(1).collect();
        match args.as_slice() {
            [flag, sockets @ ..] if flag == "--bundled" && sockets.len() <= 1 => {
                let exe = env::current_exe().map_err(|e| e.to_string())?;
                Ok(Self::Bundled(
                    exe.parent().ok_or("无法定位安装目录")?.into(),
                    sockets.first().cloned().unwrap_or_default(),
                ))
            }
            [flag, name, option, tool]
                if flag == "--instance"
                    && option == "--ghrah"
                    && !name.is_empty()
                    && !name.starts_with('-')
                    && PathBuf::from(tool).is_absolute() =>
            {
                Ok(Self::Installed {
                    name: name.clone(),
                    tool: tool.into(),
                })
            }
            _ => Err("用法：ghrah-observer-tauri --instance 实例名 --ghrah 工具链绝对路径".into()),
        }
    }

    fn query(&self, open: bool) -> Result<Connection, String> {
        let (name, mut command) = match self {
            Self::Installed { name, tool } => {
                let mut cmd = Command::new(tool);
                cmd.args(["distro", "status", name, "--json"]);
                (name.as_str(), cmd)
            }
            Self::Bundled(root, _) => {
                let mut cmd = Command::new(root.join("bin/python"));
                cmd.args(["-I", "-B"])
                    .arg(root.join("runtime.py"))
                    .arg(if open { "open" } else { "status" });
                ("desktop", cmd)
            }
        };
        let mut child = command
            .stdout(Stdio::piped())
            .stdin(Stdio::null())
            .spawn()
            .map_err(|e| format!("工具链启动失败：{e}"))?;
        let stdout = child.stdout.take().unwrap();
        let reader = thread::spawn(move || {
            let mut data = Vec::new();
            stdout
                .take(8 * 1024 * 1024)
                .read_to_end(&mut data)
                .map(|_| data)
        });
        let timeout = if open && matches!(self, Self::Bundled(..)) {
            130
        } else {
            10
        };
        let start = Instant::now();
        loop {
            if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
                if !status.success() {
                    return Err(format!(
                        "无法打开实例 {name}，请检查工具链、安装状态和实例日志"
                    ));
                }
                break;
            }
            if start.elapsed() > Duration::from_secs(timeout) {
                let _ = child.kill();
                let _ = child.wait();
                return Err("工具链查询超时，请检查实例状态".into());
            }
            thread::sleep(Duration::from_millis(50));
        }
        let data = reader
            .join()
            .map_err(|_| "读取回执失败")?
            .map_err(|e| e.to_string())?;
        let receipt = serde_json::from_slice(&data).map_err(|_| "无法解析工具链回执")?;
        let mut connection = Connection::parse(&receipt, name)?;
        if let Self::Bundled(_, sockets) = self {
            connection.prior_sockets = sockets.clone();
        }
        connection.verify_listener()?;
        Ok(connection)
    }
}

#[derive(Default)]
struct State {
    active: Option<Connection>,
    error: Option<String>,
}

fn startup(url: &Url) -> bool {
    matches!(
        url.as_str(),
        "tauri://localhost/" | "tauri://localhost/index.html"
    )
}

enum Action {
    Retry,
    Check,
    Browser,
    Exit,
}

fn monitor(
    window: WebviewWindow,
    source: Source,
    state: Arc<Mutex<State>>,
    rx: mpsc::Receiver<Action>,
) {
    let mut action = Action::Retry;
    loop {
        if matches!(action, Action::Exit) {
            return;
        }
        let previous = state.lock().unwrap().active.clone();
        let retry = matches!(action, Action::Retry);
        if retry || previous.is_some() {
            let result = source.query(retry).and_then(|current| {
                if !retry && previous.as_ref() != Some(&current) {
                    return Err("实例、安装代或 Observer 已变更，请确认后重新连接".into());
                }
                if matches!(action, Action::Browser) {
                    Command::new("xdg-open")
                        .arg(current.desktop.as_str())
                        .spawn()
                        .map_err(|e| format!("无法启动浏览器：{e}"))?;
                } else if retry {
                    let url = current.desktop.clone();
                    *state.lock().unwrap() = State {
                        active: Some(current),
                        error: None,
                    };
                    window.navigate(url).map_err(|e| e.to_string())?;
                    let _ = window.set_title("ghrah Desktop");
                }
                Ok(())
            });
            if let Err(message) = result {
                eprintln!("{message}");
                *state.lock().unwrap() = State {
                    active: None,
                    error: Some(message),
                };
                let _ = window.set_title("ghrah · 连接失败");
                let _ = window.navigate(Url::parse("tauri://localhost/index.html").unwrap());
            }
        }
        action = match rx.recv_timeout(Duration::from_secs(3)) {
            Ok(a) => a,
            Err(mpsc::RecvTimeoutError::Timeout) => Action::Check,
            Err(_) => return,
        };
    }
}

fn main() -> tauri::Result<()> {
    let source = Source::arguments().unwrap_or_else(|e| {
        eprintln!("{e}");
        std::process::exit(2)
    });
    tauri::Builder::default()
        .setup(move |app| {
            let desktop = SubmenuBuilder::new(app, "桌面")
                .text("retry", "重新连接")
                .text("browser", "在浏览器打开")
                .separator().text("close", "关闭窗口，保持实例运行").build()?;
            let menu = MenuBuilder::new(app).item(&desktop).build()?;
            let state = Arc::new(Mutex::new(State::default()));
            let allowed = state.clone();
            let page = state.clone();
            let (tx, rx) = mpsc::channel();
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("ghrah · 正在连接").inner_size(1180.0, 800.0).min_inner_size(820.0, 540.0)
                .menu(menu).disable_drag_drop_handler()
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .on_navigation(move |url| {
                    match &allowed.lock().unwrap().active {
                        None => startup(url),
                        Some(c) => c.allows(url),
                    }
                })
                .on_page_load(move |window, payload| {
                    if payload.event() == PageLoadEvent::Finished && startup(payload.url())
                        && let Some(error) = &page.lock().unwrap().error {
                        let message = serde_json::Value::String(error.clone());
                        let _ = window.eval(format!("document.getElementById('status').textContent={message};document.body.classList.add('error')"));
                    }
                })
                .build()?;
            let events = window.clone();
            let menu_tx = tx.clone();
            window.on_menu_event(move |_, event| match event.id().as_ref() {
                "close" => { let _ = events.close(); }
                "retry" => { let _ = menu_tx.send(Action::Retry); }
                "browser" => { let _ = menu_tx.send(Action::Browser); }
                _ => {}
            });
            window.on_window_event(move |event| match event {
                WindowEvent::Focused(true) => { let _ = tx.send(Action::Check); }
                WindowEvent::Destroyed => { let _ = tx.send(Action::Exit); }
                _ => {}
            });
            thread::spawn(move || monitor(window, source, state, rx));
            Ok(())
        })
        .run(tauri::generate_context!())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn startup_is_local_only() {
        assert!(startup(
            &Url::parse("tauri://localhost/index.html").unwrap()
        ));
        for url in [
            "tauri://localhost:42/",
            "tauri://localhost/index.html?x",
            "http://localhost/",
            "tauri://other/",
        ] {
            assert!(!startup(&Url::parse(url).unwrap()));
        }
    }
}
