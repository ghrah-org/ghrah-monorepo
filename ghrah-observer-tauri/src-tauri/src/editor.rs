// SPDX-License-Identifier: Apache-2.0
//! 路径只来自系统对话框。页面只持有当前连接内的文档标识，不能按路径读写。
use crate::State;
use rfd::AsyncFileDialog;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs,
    io::{ErrorKind, Read, Write},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};
use tauri::{Manager, Url, WebviewWindow, ipc::CapabilityBuilder};
use uuid::Uuid;

const LIMIT: u64 = 8 * 1024 * 1024;
type Result<T> = std::result::Result<T, &'static str>;
type Shared = Arc<Mutex<State>>;

pub fn authorize(window: &WebviewWindow, desktop: &Url) -> std::result::Result<(), String> {
    window
        .add_capability(
            CapabilityBuilder::new("desktop-editor")
                .window("main")
                .local(false)
                .remote(desktop.origin().ascii_serialization())
                .permission("editor-documents"),
        )
        .map_err(|e| e.to_string())
}

pub struct Document {
    path: PathBuf,
    digest: [u8; 32],
}

pub type Documents = Arc<Mutex<HashMap<String, Document>>>;

fn access(window: &WebviewWindow, state: &Shared) -> Result<Documents> {
    let url = window.url().map_err(|_| "expired")?;
    let state = state.lock().unwrap();
    if window.label() != "main"
        || !state
            .active
            .as_ref()
            .is_some_and(|c| c.desktop == url && c.allows(&url))
    {
        return Err("expired");
    }
    Ok(state.documents.clone())
}

fn check_page(window: &WebviewWindow, state: &Shared, docs: &Documents) -> Result<()> {
    if !Arc::ptr_eq(&access(window, state)?, docs) {
        return Err("expired");
    }
    Ok(())
}

fn read(path: &Path) -> Result<String> {
    if !path.symlink_metadata().map_err(|_| "read")?.is_file() {
        return Err("invalid");
    }
    let mut data = Vec::new();
    fs::File::open(path)
        .and_then(|file| file.take(LIMIT + 1).read_to_end(&mut data))
        .map_err(|_| "read")?;
    if data.len() > LIMIT as usize {
        return Err("large");
    }
    if data.contains(&0) {
        return Err("invalid");
    }
    String::from_utf8(data).map_err(|_| "invalid")
}

fn write(path: &Path, text: &str, expected: Option<[u8; 32]>) -> Result<()> {
    if text.len() > LIMIT as usize {
        return Err("large");
    }
    if text.contains('\0') {
        return Err("invalid");
    }
    let permissions = match path.symlink_metadata() {
        Ok(meta) if meta.is_file() && !meta.permissions().readonly() => {
            fs::OpenOptions::new()
                .write(true)
                .open(path)
                .map_err(|_| "write")?;
            Some(meta.permissions())
        }
        Err(e) if e.kind() == ErrorKind::NotFound && expected.is_none() => None,
        Err(e) if e.kind() == ErrorKind::NotFound => return Err("changed"),
        _ => return Err("write"),
    };
    // 在同一目录完成写入后再替换，失败时保留原件。另存为的覆盖确认由系统对话框负责。
    let mut temp =
        tempfile::NamedTempFile::new_in(path.parent().ok_or("write")?).map_err(|_| "write")?;
    temp.write_all(text.as_bytes()).map_err(|_| "write")?;
    if let Some(mode) = &permissions {
        temp.as_file()
            .set_permissions(mode.clone())
            .map_err(|_| "write")?;
    }
    temp.as_file().sync_all().map_err(|_| "write")?;
    if let Some(digest) = expected {
        let current = read(path).map_err(|_| "changed")?;
        if digest != <[u8; 32]>::from(Sha256::digest(current.as_bytes())) {
            return Err("changed");
        }
    }
    if permissions.is_some() {
        temp.persist(path).map_err(|_| "write")?;
    } else {
        temp.persist_noclobber(path).map_err(|_| "write")?;
    }
    Ok(())
}

fn register(docs: &mut HashMap<String, Document>, path: PathBuf, text: &str) -> Value {
    let token = Uuid::new_v4().to_string();
    let name = path
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    docs.insert(
        token.clone(),
        Document {
            path,
            digest: Sha256::digest(text.as_bytes()).into(),
        },
    );
    json!({ "token": token, "name": name })
}

#[tauri::command]
pub async fn editor_open(
    window: WebviewWindow,
    state: tauri::State<'_, Shared>,
) -> Result<Option<Value>> {
    let docs = access(&window, &state)?;
    let Some(file) = AsyncFileDialog::new()
        .set_parent(&window)
        .set_title("打开文本文件以编辑")
        .pick_file()
        .await
    else {
        return Ok(None);
    };
    check_page(&window, &state, &docs)?;
    let text = read(file.path())?;
    let mut result = register(&mut docs.lock().unwrap(), file.path().to_owned(), &text);
    result["text"] = Value::String(text);
    Ok(Some(result))
}

#[tauri::command]
pub async fn editor_save(
    window: WebviewWindow,
    state: tauri::State<'_, Shared>,
    token: Option<String>,
    text: String,
) -> Result<Option<Value>> {
    let docs = access(&window, &state)?;
    let chosen = if token.is_none() {
        let Some(file) = AsyncFileDialog::new()
            .set_parent(&window)
            .set_title("另存为")
            .set_file_name("Untitled.txt")
            .save_file()
            .await
        else {
            return Ok(None);
        };
        check_page(&window, &state, &docs)?;
        Some(file.path().to_owned())
    } else {
        None
    };
    let mut docs = docs.lock().unwrap();
    let (path, expected) = if let Some(token) = token.as_ref() {
        let file = docs.get(token).ok_or("expired")?;
        (file.path.clone(), Some(file.digest))
    } else {
        (chosen.ok_or("write")?, None)
    };
    write(&path, &text, expected)?;
    if let Some(token) = token {
        docs.remove(&token);
    }
    Ok(Some(register(&mut docs, path, &text)))
}

#[tauri::command]
pub fn editor_release(state: tauri::State<'_, Shared>, token: String) {
    state
        .lock()
        .unwrap()
        .documents
        .lock()
        .unwrap()
        .remove(&token);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn save_and_reopen_without_exposing_the_directory() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("本地 文本.txt");
        write(&path, "原文", None).unwrap();
        let mut docs = HashMap::new();
        let grant = register(&mut docs, path.clone(), &read(&path).unwrap());
        assert_eq!(grant["name"], "本地 文本.txt");
        assert!(!grant.to_string().contains(dir.path().to_str().unwrap()));
        let file = &docs[grant["token"].as_str().unwrap()];
        write(&file.path, "新内容\r\n", Some(file.digest)).unwrap();
        assert_eq!(read(&path).unwrap(), "新内容\r\n");
        assert_eq!(write(&path, "过期修改", Some(file.digest)), Err("changed"));
        assert_eq!(read(&path).unwrap(), "新内容\r\n");
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 1);
        fs::remove_file(&path).unwrap();
        assert_eq!(write(&path, "过期修改", Some(file.digest)), Err("changed"));
        assert!(!path.exists());
    }

    #[test]
    fn reject_binary_and_oversized_text_without_truncating() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("file");
        for data in [b"\0".as_slice(), &[255]] {
            fs::write(&path, data).unwrap();
            assert_eq!(read(&path), Err("invalid"));
        }
        fs::write(&path, "original").unwrap();
        assert_eq!(write(&path, "\0", None), Err("invalid"));
        assert_eq!(
            write(&path, &"x".repeat(LIMIT as usize + 1), None),
            Err("large")
        );
        assert_eq!(read(&path).unwrap(), "original");
    }

    #[cfg(unix)]
    #[test]
    fn link_replacement_cannot_redirect_a_save() {
        let dir = tempfile::tempdir().unwrap();
        let target = dir.path().join("target");
        let link = dir.path().join("link");
        fs::write(&target, "original").unwrap();
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert_eq!(read(&link), Err("invalid"));
        assert_eq!(write(&link, "modified", None), Err("write"));
        assert_eq!(read(&target).unwrap(), "original");
    }
}
