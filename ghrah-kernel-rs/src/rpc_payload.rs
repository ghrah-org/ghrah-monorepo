//! 普通调用的正文引用校验和等待回执编码。引用的格式校验不授予领取权。
use crate::framing::{Frame, Meta, Result, encode};
use ciborium::Value;

pub fn reference_error(
    frame: &Frame,
    direction: &str,
    generation: Option<&str>,
) -> Option<&'static str> {
    let raw = frame.meta.get("rpc_payload_ref")?;
    let invalid = Some("INVALID_ARGUMENT");
    if raw.as_map().is_none_or(|pairs| pairs.len() != 5) {
        return invalid;
    }
    let Ok(fields) = raw.deserialized::<Meta>() else {
        return invalid;
    };
    let text = |key: &str| {
        fields
            .get(key)
            .and_then(Value::as_text)
            .filter(|s| !s.is_empty())
    };
    let Some(version) = fields.get("version").and_then(Value::as_integer) else {
        return invalid;
    };
    if !matches!(frame.opaque_payload, Value::Null)
        || frame.error.is_some()
        || text("direction") != Some(direction)
        || text("admission_generation").is_none()
        || text("reference").is_none()
        || fields
            .get("length")
            .and_then(Value::as_integer)
            .and_then(|v| u64::try_from(v).ok())
            .is_none()
    {
        return invalid;
    }
    if version != 1.into() || generation.is_none() {
        return Some("NOT_SUPPORTED");
    }
    (text("admission_generation") != generation).then_some("STALE_REFERENCE")
}

/// 只操作本次发送的信封，原始调用终态仍可供下一次等待使用。
pub fn encode_wait(mut reply: Frame) -> Result<Vec<u8>> {
    match encode(&reply) {
        Err(e) if e.code == "MESSAGE_TOO_LARGE" => (),
        result => return result,
    }
    reply.opaque_payload = Value::Null;
    reply.meta.remove("rpc_payload_ref");
    if let Some(Value::Text(status)) = reply.meta.get_mut("delivery_status")
        && status == "DELIVERED"
    {
        *status = "MESSAGE_TOO_LARGE".into();
    }
    match encode(&reply) {
        Err(e) if e.code == "MESSAGE_TOO_LARGE" => (),
        result => return result,
    }
    // 保留错误码优先。错误码自身超限时，仍需交付派发和效果证据。
    for (key, replacement) in [
        ("message", "错误详情超出消息上限"),
        ("code", "MESSAGE_TOO_LARGE"),
    ] {
        let Some(Value::Map(error)) = reply.meta.get_mut("call_error") else {
            break;
        };
        if let Some((_, value)) = error.iter_mut().find(|(k, _)| k.as_text() == Some(key)) {
            *value = Value::Text(replacement.into());
        }
        match encode(&reply) {
            Err(e) if e.code == "MESSAGE_TOO_LARGE" => (),
            result => return result,
        }
    }
    encode(&Frame::reply(
        reply.req_id,
        Err(crate::framing::Fault::new("MESSAGE_TOO_LARGE")),
    ))
}
