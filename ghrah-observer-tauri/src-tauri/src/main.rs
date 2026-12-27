// SPDX-License-Identifier: Apache-2.0
#![cfg_attr(all(windows, not(test)), windows_subsystem = "windows")]
mod connection;
mod editor;
mod platform;
use platform::STARTUP;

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
    Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent,
    menu::{MenuBuilder, SubmenuBuilder},
    webview::{NewWindowResponse, PageLoadEvent},
};

enum Source {
    Installed {
        name: String,
        tool: PathBuf,
    },
    #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
    Bundled {
        root: PathBuf,
        sockets: String,
        status_only: bool,
    },
}

fn managed(args: &[String]) -> Option<(PathBuf, bool)> {
    let [flag, root, rest @ ..] = args else {
        return None;
    };
    let root = PathBuf::from(root);
    if flag != "--managed" || !root.is_absolute() {
        return None;
    }
    match rest {
        [] => Some((root, false)),
        [arg] if arg == "--verify-desktop" => Some((root, true)),
        _ => None,
    }
}

impl Source {
    fn arguments() -> Result<Self, String> {
        let args: Vec<_> = env::args().skip(1).collect();
        #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
        if let Some((root, status_only)) = managed(&args) {
            let sockets = env::var("GHRAH_PRIOR_SOCKETS").unwrap_or_default();
            return Ok(Self::Bundled {
                root,
                sockets,
                status_only,
            });
        }
        match args.as_slice() {
            #[cfg(all(windows, feature = "windows-bundle"))]
            [] | [_] if args.is_empty() || args[0] == "--verify-desktop" => {
                let exe = env::current_exe().map_err(|e| e.to_string())?;
                let root = exe.parent().ok_or("无法定位安装目录")?.join("runtime");
                Ok(Self::Bundled {
                    root,
                    sockets: String::new(),
                    status_only: false,
                })
            }
            [] if cfg!(any(windows, target_os = "macos")) => {
                let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
                    .ok_or("缺少用户目录")?;
                let tool = PathBuf::from(home)
                    .join(".local/bin")
                    .join(if cfg!(windows) { "ghrah.exe" } else { "ghrah" });
                Ok(Self::Installed {
                    name: "ghrah".into(),
                    tool,
                })
            }
            #[cfg(target_os = "linux")]
            [flag, sockets @ ..] if flag == "--bundled" && sockets.len() <= 1 => {
                let exe = env::current_exe().map_err(|e| e.to_string())?;
                Ok(Self::Bundled {
                    root: exe.parent().ok_or("无法定位安装目录")?.into(),
                    sockets: sockets.first().cloned().unwrap_or_default(),
                    status_only: false,
                })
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

    fn query(&self, _open: bool) -> Result<Connection, String> {
        let (name, mut command) = match self {
            Self::Installed { name, tool } => {
                if !tool.is_file() {
                    return Err(format!(
                        "尚未找到 ghrah 工具链。\n请检查文件 {} 或通过 --instance 实例名 --ghrah 工具链绝对路径 指定已有实例。",
                        tool.display()
                    ));
                }
                let mut cmd = Command::new(tool);
                cmd.args(["distro", "status", name, "--json"]);
                (name.as_str(), cmd)
            }
            #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
            Self::Bundled {
                root, status_only, ..
            } => {
                let python = if cfg!(windows) {
                    "python/cpython-3.15.2-windows-x86_64-none/python.exe"
                } else {
                    "bin/python"
                };
                let mut cmd = Command::new(root.join(python));
                cmd.current_dir(root);
                cmd.args(["-I", "-B"])
                    .arg(root.join("runtime.py"))
                    .arg(if _open && !status_only {
                        "open"
                    } else {
                        "status"
                    });
                ("desktop", cmd)
            }
        };
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command
                .creation_flags(0x08000000)
                .env("PYTHONIOENCODING", "utf-8");
        }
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
        #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
        let timeout = if _open && matches!(self, Self::Bundled { .. }) {
            130
        } else {
            10
        };
        #[cfg(not(any(target_os = "linux", all(windows, feature = "windows-bundle"))))]
        let timeout = 10;
        let start = Instant::now();
        loop {
            if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
                if !status.success() {
                    #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
                    if matches!(self, Self::Bundled { .. }) {
                        return Err(
                            "桌面专用实例未就绪，请检查安装日志及 4112 端口，然后重试。".into()
                        );
                    }
                    return Err(format!(
                        "桌面宿主已启动。无法连接实例 {name}，请先通过 ghrah distro start {name} 启动已安装的实例。"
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
        let connection = Connection::parse(&receipt, name)?;
        #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
        let mut connection = connection;
        #[cfg(any(target_os = "linux", all(windows, feature = "windows-bundle")))]
        if let Self::Bundled { sockets, .. } = self {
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
    documents: editor::Documents,
}

fn startup(url: &Url) -> bool {
    url.as_str() == STARTUP || STARTUP.strip_suffix("index.html") == Some(url.as_str())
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
    welcome: bool,
    rx: mpsc::Receiver<Action>,
) {
    let mut action = if welcome {
        Action::Check
    } else {
        Action::Retry
    };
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
                    platform::browser(&current.desktop)?;
                } else if retry {
                    let url = current.desktop.clone();
                    editor::authorize(&window, &url)?;
                    *state.lock().unwrap() = State {
                        active: Some(current),
                        ..State::default()
                    };
                    window.navigate(url).map_err(|e| e.to_string())?;
                    let _ = window.set_title("ghrah Desktop");
                }
                Ok(())
            });
            if let Err(message) = result {
                eprintln!("{message}");
                *state.lock().unwrap() = State {
                    error: Some(message),
                    ..State::default()
                };
                let _ = window.set_title("ghrah · 连接失败");
                let _ = window.navigate(Url::parse(STARTUP).unwrap());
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
    let welcome = cfg!(any(
        all(windows, not(feature = "windows-bundle")),
        target_os = "macos"
    )) && env::args_os().len() == 1;
    let args: Vec<_> = env::args().skip(1).collect();
    let verify = cfg!(all(windows, feature = "windows-bundle")) && args == ["--verify-desktop"]
        || cfg!(any(
            target_os = "linux",
            all(windows, feature = "windows-bundle")
        )) && managed(&args).is_some_and(|(_, check)| check);
    if args == ["--host-info"] {
        let info = serde_json::json!({
            "version": env!("CARGO_PKG_VERSION"),
            "managed": cfg!(any(target_os = "linux", all(windows, feature = "windows-bundle"))),
            "entry": "/desktop",
            "editor": 1,
            "runtime": 1,
            "python": "3.15.2",
        });
        println!("{info}");
        return Ok(());
    }
    let smoke = env::args().skip(1).eq(["--verify-webview"]);
    let source = (!smoke).then(|| {
        Source::arguments().unwrap_or_else(|e| {
            eprintln!("{e}");
            std::process::exit(2)
        })
    });
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            editor::editor_open,
            editor::editor_save,
            editor::editor_release
        ])
        .setup(move |app| {
            let desktop = SubmenuBuilder::new(app, "桌面")
                .text("retry", "连接本机实例")
                .text("browser", "在浏览器打开")
                .separator().text("close", "关闭窗口，保持实例运行").build()?;
            let menu = MenuBuilder::new(app);
            // macOS 把第一个子菜单用作应用菜单，另留「桌面」供用户连接实例。
            #[cfg(target_os = "macos")]
            let menu = menu.item(
                &SubmenuBuilder::new(app, "ghrah Observer")
                    .hide().separator().quit().build()?,
            );
            let menu = menu.item(&desktop).build()?;
            let state = Arc::new(Mutex::new(State::default()));
            app.manage(state.clone());
            let allowed = state.clone();
            let page = state.clone();
            let (tx, rx) = mpsc::channel();
            app.set_menu(menu)?;
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .visible(!smoke && !verify).title(if welcome { "ghrah Desktop" } else { "ghrah · 正在连接" }).inner_size(1180.0, 800.0).min_inner_size(820.0, 540.0)
                .disable_drag_drop_handler()
                .initialization_script("window.__GHRAH_EDITOR__ = true;")
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .on_navigation(move |url| {
                    let mut state = allowed.lock().unwrap();
                    let accepted = state.active.as_ref().map_or_else(|| startup(url), |c| c.allows(url));
                    if accepted { state.documents = editor::Documents::default(); }
                    accepted
                })
                .on_page_load(move |window, payload| {
                    if payload.event() != PageLoadEvent::Finished {
                        return;
                    }
                    if verify {
                        let state = page.lock().unwrap();
                        if state.active.as_ref().is_some_and(|c| c.desktop == *payload.url() && c.allows(payload.url())) {
                            window.app_handle().exit(0);
                        } else if state.error.is_some() {
                            window.app_handle().exit(1);
                        }
                        return;
                    }
                    if smoke && startup(payload.url()) {
                        window.app_handle().exit(0);
                        return;
                    }
                    if !startup(payload.url()) {
                        return;
                    }
                    let error = page.lock().unwrap().error.clone();
                    if let Some(error) = error {
                        let message = serde_json::Value::String(error);
                        let _ = window.eval(format!("document.getElementById('status').textContent={message};document.body.classList.add('error')"));
                    } else if welcome {
                        let version = format!("{} · {} · {}", env!("CARGO_PKG_VERSION"), env::consts::OS, env::consts::ARCH);
                        let _ = window.eval(format!("document.getElementById('version').textContent={version:?};document.body.classList.add('welcome')"));
                    }
                })
                .build()?;
            let events = window.clone();
            let menu_tx = tx.clone();
            app.on_menu_event(move |_, event| match event.id().as_ref() {
                "close" => { let _ = events.close(); }
                "retry" => { let _ = menu_tx.send(Action::Retry); }
                "browser" => { let _ = menu_tx.send(Action::Browser); }
                _ => {}
            });
            window.on_window_event(move |event| match event {
                WindowEvent::Focused(true) if !verify => { let _ = tx.send(Action::Check); }
                WindowEvent::Destroyed => { let _ = tx.send(Action::Exit); }
                _ => {}
            });
            if let Some(source) = source {
                thread::spawn(move || monitor(window, source, state, welcome, rx));
            }
            if smoke || verify {
                let handle = app.handle().clone();
                thread::spawn(move || {
                    thread::sleep(Duration::from_secs(if verify { 150 } else { 20 }));
                    handle.exit(1);
                });
            }
            Ok(())
        })
        .run(tauri::generate_context!())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn managed_requires_absolute_base_and_exact_mode() {
        let root = env::current_dir().unwrap().display().to_string();
        let mut args = vec!["--managed".into(), root];
        assert!(!managed(&args).unwrap().1);
        args.push("--verify-desktop".into());
        assert!(managed(&args).unwrap().1);
        args.push("extra".into());
        assert!(managed(&args).is_none());
        assert!(managed(&["--managed".into(), "relative".into()]).is_none());
    }

    #[test]
    fn startup_is_local_only() {
        assert!(startup(&Url::parse(STARTUP).unwrap()));
        assert!(!startup(&Url::parse(&format!("{STARTUP}?x")).unwrap()));
        assert!(!startup(&Url::parse(&format!("{STARTUP}#x")).unwrap()));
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
