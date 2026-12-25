// SPDX-License-Identifier: Apache-2.0
use std::io;
use tauri::Url;

#[cfg(windows)]
pub const STARTUP: &str = "http://tauri.localhost/index.html";
#[cfg(not(windows))]
pub const STARTUP: &str = "tauri://localhost/index.html";

#[cfg(windows)]
pub fn browser(url: &Url) -> Result<(), String> {
    use std::ptr::null;
    use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
    let target: Vec<_> = url.as_str().encode_utf16().chain([0]).collect();
    // 地址来自已核验的实例，传入 NUL 结尾的 UTF-16 缓冲区，不交给命令解释器。
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            null(),
            target.as_ptr(),
            null(),
            null(),
            SW_SHOWNORMAL,
        )
    };
    if result as isize <= 32 {
        return Err("无法启动系统浏览器".into());
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn browser(url: &Url) -> Result<(), String> {
    let program = if cfg!(target_os = "macos") {
        "/usr/bin/open"
    } else {
        "xdg-open"
    };
    let mut child = std::process::Command::new(program)
        .arg(url.as_str())
        .spawn()
        .map_err(|e| format!("无法启动浏览器：{e}"))?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

#[cfg(target_os = "macos")]
pub fn owns_listener(pid: u32, port: u16, _: &str) -> io::Result<bool> {
    let output = std::process::Command::new("/usr/sbin/lsof")
        .args([
            "-nP",
            "-a",
            "-p",
            &pid.to_string(),
            &format!("-iTCP@127.0.0.1:{port}"),
            "-sTCP:LISTEN",
            "-Fn",
        ])
        .output()?;
    let fields = String::from_utf8_lossy(&output.stdout);
    Ok(output.status.success()
        && fields.lines().any(|s| s == format!("p{pid}"))
        && fields.lines().any(|s| s == format!("n127.0.0.1:{port}")))
}

#[cfg(windows)]
pub fn owns_listener(pid: u32, port: u16, _: &str) -> io::Result<bool> {
    use windows_sys::Win32::{
        Foundation::ERROR_INSUFFICIENT_BUFFER,
        NetworkManagement::IpHelper::{
            GetExtendedTcpTable, MIB_TCPROW_OWNER_PID, TCP_TABLE_OWNER_PID_LISTENER,
        },
        Networking::WinSock::AF_INET,
    };
    let mut words = vec![0u32; 1024];
    loop {
        let mut bytes = (words.len() * size_of::<u32>()) as u32;
        // Windows 以 DWORD 项数开头，后接按 DWORD 对齐的 IPv4 监听记录。
        let result = unsafe {
            GetExtendedTcpTable(
                words.as_mut_ptr().cast(),
                &mut bytes,
                0,
                AF_INET.into(),
                TCP_TABLE_OWNER_PID_LISTENER,
                0,
            )
        };
        if result == ERROR_INSUFFICIENT_BUFFER && bytes as usize > size_of_val(words.as_slice()) {
            words.resize((bytes as usize).div_ceil(4), 0);
            continue;
        }
        if result != 0 {
            return Err(io::Error::from_raw_os_error(result as i32));
        }
        let count = words[0] as usize;
        if count > (words.len() - 1) / (size_of::<MIB_TCPROW_OWNER_PID>() / 4) {
            return Err(io::Error::from(io::ErrorKind::InvalidData));
        }
        // MIB_TCPROW_OWNER_PID 仅包含六个 u32，长度与对齐均由上面的缓冲区保证。
        let rows = unsafe {
            std::slice::from_raw_parts(words[1..].as_ptr().cast::<MIB_TCPROW_OWNER_PID>(), count)
        };
        let mut matches = rows.iter().filter(|row| {
            row.dwLocalAddr.to_ne_bytes() == [127, 0, 0, 1]
                && u16::from_be(row.dwLocalPort as u16) == port
        });
        return Ok(
            matches.next().is_some_and(|row| row.dwOwningPid == pid) && matches.next().is_none()
        );
    }
}

#[cfg(target_os = "linux")]
pub fn owns_listener(pid: u32, port: u16, prior: &str) -> io::Result<bool> {
    use std::{fs, path::PathBuf};
    let address = format!("0100007F:{port:04X}");
    let table = fs::read_to_string("/proc/net/tcp")?;
    let mut listeners = table.lines().filter_map(|line| {
        let fields: Vec<_> = line.split_ascii_whitespace().collect();
        (fields.get(1) == Some(&address.as_str()) && fields.get(3) == Some(&"0A"))
            .then(|| fields.get(9).copied())
            .flatten()
    });
    let Some(inode) = listeners.next() else {
        return Ok(false);
    };
    if listeners.next().is_some() {
        return Ok(false);
    }
    let expected = PathBuf::from(format!("socket:[{inode}]"));
    // Arch 后备库在新的用户命名空间内挂载，不能读取之前窗口的进程链接。
    // 仍须用当前监听表核对原套接字，端口相同而 inode 变化时拒绝。
    let key = format!("{pid}:socket:[{inode}]");
    if prior.split(',').any(|item| item == key) {
        return Ok(true);
    }
    for entry in fs::read_dir(format!("/proc/{pid}/fd"))? {
        if fs::read_link(entry?.path()).is_ok_and(|link| link == expected) {
            return Ok(true);
        }
    }
    Ok(false)
}
