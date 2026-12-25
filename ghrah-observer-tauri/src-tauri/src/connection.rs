// SPDX-License-Identifier: Apache-2.0
use serde_json::Value;
use std::{fs, io, path::PathBuf};
use tauri::Url;

#[derive(Debug, PartialEq, Clone)]
pub struct Connection {
    pub desktop: Url,
    generation: String,
    supervisor: u32,
    observer: u32,
    instance_id: String,
    pub prior_sockets: String,
}

fn pid(value: &Value) -> Result<u32, String> {
    value
        .as_u64()
        .and_then(|n| u32::try_from(n).ok())
        .filter(|n| *n > 0)
        .ok_or_else(|| "缺少进程身份".into())
}

fn field(value: &Value) -> Result<String, String> {
    value
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .map(String::from)
        .ok_or_else(|| "缺少安装代或服务身份".into())
}

fn desktop(raw: &str) -> Result<Url, String> {
    let port = raw
        .strip_prefix("http://127.0.0.1:")
        .and_then(|p| p.parse::<u16>().ok())
        .filter(|p| *p != 0 && raw == format!("http://127.0.0.1:{p}"))
        .ok_or("仅允许明确端口的本机 Observer 地址")?;
    Url::parse(&format!("http://127.0.0.1:{port}/desktop")).map_err(|e| e.to_string())
}

impl Connection {
    pub fn parse(receipt: &Value, name: &str) -> Result<Self, String> {
        let data = &receipt["data"];
        let installation = &data["installation"];
        let init = &data["init"];
        let service = &init["services"]["observer"];
        let url = &data["addresses"]["observer"];
        if receipt["schema"] != 1 || receipt["scope"] != "user" || data["name"] != name {
            return Err("工具链返回了其他实例或未知格式的回执".into());
        }
        if installation["state"] != "ready" || data["generation"] != installation["generation"] {
            return Err("当前安装代与运行实例不一致，请检查实例状态".into());
        }
        if data["state"] != "running" || init["live"] != true || service["phase"] != "ready" {
            return Err("实例或 Observer 尚未就绪，请检查服务后重试".into());
        }
        if url != &service["details"]["observer_url"] {
            return Err("Observer 地址与服务回执不符".into());
        }
        Ok(Self {
            desktop: desktop(url.as_str().ok_or("缺少 Observer 地址")?)?,
            generation: field(&data["generation"])?,
            supervisor: pid(&data["pid"])?,
            observer: pid(&service["pid"])?,
            instance_id: field(&service["instance_id"])?,
            prior_sockets: String::new(),
        })
    }

    // Linux 下把监听套接字与服务回执中的进程绑定，端口相同不足以判定服务相同。
    pub fn verify_listener(&self) -> Result<(), String> {
        let port = self.desktop.port_or_known_default().unwrap();
        match owns_listener(self.observer, port, &self.prior_sockets) {
            Ok(true) => Ok(()),
            Ok(false) => Err("本机端口已关闭或由其他进程占用".into()),
            Err(e) => Err(format!("无法核对 Observer 监听进程：{e}")),
        }
    }

    pub fn allows(&self, url: &Url) -> bool {
        url.origin() == self.desktop.origin()
            && url.username().is_empty()
            && url.password().is_none()
            && self.verify_listener().is_ok()
    }
}

fn owns_listener(pid: u32, port: u16, prior: &str) -> io::Result<bool> {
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::net::TcpListener;

    #[test]
    fn only_exact_loopback_origins() {
        assert_eq!(
            desktop("http://127.0.0.1:38147").unwrap().as_str(),
            "http://127.0.0.1:38147/desktop"
        );
        for url in [
            "http://localhost:4112",
            "http://127.0.0.1:4112/other",
            "http://127.0.0.1:0",
            "https://example.org",
            "http://user@127.0.0.1:4112",
            "http://127.0.0.1:4112?x",
            "http://127.0.0.1:4112#frag",
            "http://127.0.0.1:04112",
            "http://127.0.0.1:65536",
            "http://127.0.0.1:4112/",
            "http://127.1:4112",
            "http://127.0.0.1",
        ] {
            assert!(desktop(url).is_err(), "{url}");
        }
    }

    fn receipt(port: u16) -> Value {
        let url = format!("http://127.0.0.1:{port}");
        json!({"schema":1, "scope":"user", "data":{
            "name":"a","state":"running","generation":"g","pid":22,
            "installation":{"state":"ready","generation":"g"},
            "addresses":{"observer":url},"init":{"live":true,"services":{
                "observer":{"phase":"ready","pid":std::process::id(),"instance_id":"i",
                "details":{"observer_url":url}}
            }}
        }})
    }

    #[test]
    fn requires_matching_live_receipts() {
        let valid = receipt(4112);
        assert!(Connection::parse(&valid, "b").is_err());
        for key in [
            "/schema",
            "/scope",
            "/data/pid",
            "/data/generation",
            "/data/state",
            "/data/installation/generation",
            "/data/installation/state",
            "/data/init/live",
            "/data/init/services/observer/phase",
            "/data/init/services/observer/instance_id",
            "/data/init/services/observer/pid",
            "/data/init/services/observer/details/observer_url",
        ] {
            let mut invalid = valid.clone();
            *invalid.pointer_mut(key).unwrap() = Value::Null;
            assert!(Connection::parse(&invalid, "a").is_err(), "{key}");
        }
        let first = Connection::parse(&valid, "a").unwrap();
        let mut next = valid.clone();
        next["data"]["init"]["services"]["observer"]["instance_id"] = json!("new");
        assert_ne!(first, Connection::parse(&next, "a").unwrap());
        next["data"]["generation"] = json!("new");
        assert!(Connection::parse(&next, "a").is_err());
    }

    #[test]
    fn navigation_requires_the_same_live_listener() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let mut c = Connection::parse(&receipt(port), "a").unwrap();
        assert!(c.allows(&c.desktop));
        assert!(!c.allows(&Url::parse("https://example.org/").unwrap()));
        c.observer = u32::MAX;
        assert!(!c.allows(&c.desktop));
        c.observer = std::process::id();
        drop(listener);
        assert!(!c.allows(&c.desktop));
    }
}
