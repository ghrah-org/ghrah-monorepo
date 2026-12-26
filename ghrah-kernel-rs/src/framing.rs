//! mechanism-e1 的长度帧和控制信封。

use std::{collections::BTreeMap, io};

use ciborium::Value;
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncRead, AsyncReadExt};

pub const MAX_FRAME_BYTES: usize = 65_536;

pub type Meta = BTreeMap<String, Value>;
pub type Result<T> = std::result::Result<T, Fault>;

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Fault {
    pub code: String,
    pub message: String,
}

impl Fault {
    pub fn new(code: &str) -> Self {
        Self {
            code: code.into(),
            message: code.into(),
        }
    }
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Frame {
    pub profile: String,
    pub kind: String,
    pub req_id: u64,
    #[serde(default)]
    pub meta: Meta,
    #[serde(default = "null")]
    pub opaque_payload: Value,
    #[serde(default)]
    pub error: Option<Fault>,
}

fn null() -> Value {
    Value::Null
}

impl Frame {
    pub fn require_ok(self) -> Result<Self> {
        if let Some(error) = self.error {
            Err(error)
        } else {
            Ok(self)
        }
    }

    pub fn new(kind: &str, req_id: u64, meta: Meta, opaque_payload: Value) -> Self {
        Self {
            profile: "mechanism-e1".into(),
            kind: kind.into(),
            req_id,
            meta,
            opaque_payload,
            error: None,
        }
    }

    pub fn reply(id: u64, result: Result<(Meta, Value)>) -> Self {
        match result {
            Ok((meta, payload)) => Self::new("response", id, meta, payload),
            Err(error) => Self {
                error: Some(error),
                ..Self::new("response", id, Meta::new(), Value::Null)
            },
        }
    }
}

pub fn encode(frame: &Frame) -> Result<Vec<u8>> {
    let mut bytes = vec![0; 4];
    ciborium::into_writer(frame, &mut bytes).map_err(|_| Fault::new("PROTOCOL_ERROR"))?;
    let size = bytes.len() - 4;
    if size > MAX_FRAME_BYTES {
        return Err(Fault::new("MESSAGE_TOO_LARGE"));
    }
    bytes[..4].copy_from_slice(&(size as u32).to_be_bytes());
    Ok(bytes)
}

pub async fn read_with_clock(
    reader: &mut (impl AsyncRead + Unpin),
    clock: impl Fn() -> u64,
) -> io::Result<(Frame, u64, u64)> {
    let size = reader.read_u32().await? as usize;
    if !(1..=MAX_FRAME_BYTES).contains(&size) {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "frame length"));
    }
    let mut bytes = vec![0; size];
    reader.read_exact(&mut bytes).await?;
    let received = clock();
    let frame = decode(&bytes)?;
    Ok((frame, received, clock()))
}

pub fn decode(bytes: &[u8]) -> io::Result<Frame> {
    let frame: Frame = ciborium::from_reader(bytes).map_err(io::Error::other)?;
    if frame.profile != "mechanism-e1"
        || frame.req_id == 0
        || !matches!(frame.kind.as_str(), "request" | "response" | "event")
        || !matches!(frame.opaque_payload, Value::Null | Value::Bytes(_))
    {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "envelope"));
    }
    Ok(frame)
}

#[cfg(test)]
mod tests {
    use serde_json::Value as Json;
    use tokio::io::AsyncWriteExt;

    use super::*;

    #[tokio::test(flavor = "current_thread")]
    async fn reads_fragmented_frames_and_rejects_oversize() {
        let (mut writer, mut reader) = tokio::io::duplex(32);
        let message = Frame::new("request", 42, Meta::new(), Value::Null);
        let bytes = encode(&message).unwrap();
        let write = async {
            writer.write_all(&bytes[..2]).await.unwrap();
            tokio::task::yield_now().await;
            writer.write_all(&bytes[2..]).await.unwrap();
            writer.write_u32(65_537).await.unwrap();
        };
        let check = async {
            assert_eq!(
                read_with_clock(&mut reader, || 0).await.unwrap().0.req_id,
                42
            );
            assert_eq!(
                read_with_clock(&mut reader, || 0).await.unwrap_err().kind(),
                io::ErrorKind::InvalidData
            );
        };
        tokio::join!(write, check);
    }

    #[test]
    fn reads_pinned_python_and_node_vectors() {
        check_vectors(
            include_bytes!("../../ghrah-kernel/tests/fixtures/mechanism-e1-interop.json"),
            11,
        );
    }

    #[test]
    fn reads_shared_mapping_v1_vectors_as_e1() {
        let contract: Json = serde_json::from_slice(include_bytes!(
            "../../contracts/kernel/shared-mapping/v1/contract.json"
        ))
        .unwrap();
        assert_eq!(contract["profile"], "mechanism-e1");
        assert_eq!(contract["version"], 1);
        assert_eq!(contract["operations"]["next"]["required"][0], "transfer");
        assert_eq!(
            contract["operations"]["policy_configure"]["required"][0],
            "admin_cap"
        );
        assert_eq!(
            contract["errors"]["drain_expired"],
            "MAPPING_DRAIN_TIMED_OUT"
        );
        assert_eq!(
            contract["errors"]["previous_window_unsettled"],
            "MAPPING_WINDOW_BUSY"
        );
        assert_eq!(
            contract["compatibility"]["formal_enabled_by_default"],
            false
        );
        check_vectors(
            include_bytes!("../../contracts/kernel/shared-mapping/v1/e1-vectors.json"),
            59,
        );
    }

    #[test]
    fn reads_rpc_payload_v1_vectors_as_e1() {
        check_vectors(
            include_bytes!("../../contracts/kernel/rpc-payload/v1/e1-vectors.json"),
            18,
        );
    }

    fn unhex(encoded: &str) -> Vec<u8> {
        assert!(encoded.len().is_multiple_of(2));
        encoded
            .as_bytes()
            .as_chunks::<2>()
            .0
            .iter()
            .map(|digit| u8::from_str_radix(std::str::from_utf8(digit).unwrap(), 16).unwrap())
            .collect()
    }

    fn check_vectors(data: &[u8], count: usize) {
        let vectors: Json = serde_json::from_slice(data).unwrap();
        let vectors = vectors.as_object().unwrap();
        assert_eq!(vectors.len(), count);
        let mut identical = 0;
        let mut resized = Vec::new();
        for (name, case) in vectors {
            let bytes = unhex(case["frame"].as_str().unwrap());
            let size = u32::from_be_bytes(bytes[..4].try_into().unwrap());
            assert_eq!(size as usize, bytes.len() - 4, "{name}");
            assert!((1..=MAX_FRAME_BYTES).contains(&(size as usize)), "{name}");
            let frame = decode(&bytes[4..]).unwrap();
            let expected = &case["envelope"];
            let payload = match &expected["opaque_payload"] {
                Json::Null => Value::Null,
                Json::String(hex) => Value::Bytes(unhex(hex)),
                _ => panic!("{name}: 无效的载荷向量"),
            };
            let roundtrip = encode(&frame).unwrap();
            // CBOR 映射键序和浮点宽度可能不同，分别报告字节一致性与尺寸变化。
            identical += usize::from(roundtrip == bytes);
            if roundtrip.len() != bytes.len() {
                resized.push((name, size, roundtrip.len() - 4));
            }
            assert_eq!(
                u32::from_be_bytes(roundtrip[..4].try_into().unwrap()) as usize,
                roundtrip.len() - 4
            );
            let decoded = decode(&roundtrip[4..]).unwrap();
            for actual in [frame, decoded] {
                assert_eq!(actual.profile, expected["profile"], "{name}");
                assert_eq!(actual.kind, expected["kind"], "{name}");
                assert_eq!(
                    actual.req_id,
                    expected["req_id"].as_u64().unwrap(),
                    "{name}"
                );
                assert_eq!(actual.opaque_payload, payload, "{name}");
                assert_eq!(
                    serde_json::to_value(actual.meta).unwrap(),
                    expected["meta"],
                    "{name}"
                );
                assert_eq!(
                    serde_json::to_value(actual.error).unwrap(),
                    expected["error"],
                    "{name}"
                );
            }
        }
        eprintln!("逐字节相同 {identical}/{count}，长度变化（样例、上游、Rust）{resized:?}");
    }
}
