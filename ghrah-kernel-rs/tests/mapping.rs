//! 以共同 E1 样例直接驱动运行时使用的协商、控制与预算判断。
use ciborium::Value;
use ghrah_kernel_rs::{
    framing::{Frame, Meta, decode},
    mapping::{Usage, operation, producer, reader},
};
use serde_json::{Value as Json, json};
use std::collections::{BTreeMap, HashSet};

fn vectors() -> BTreeMap<String, Frame> {
    let vectors: BTreeMap<String, Json> = serde_json::from_str(include_str!(
        "../../contracts/kernel/shared-mapping/v1/e1-vectors.json"
    ))
    .unwrap();
    vectors
        .into_iter()
        .map(|(name, vector)| {
            let hex = vector["frame"].as_str().unwrap();
            let bytes: Vec<u8> = (0..hex.len())
                .step_by(2)
                .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).unwrap())
                .collect();
            (name, decode(&bytes[4..]).unwrap())
        })
        .collect()
}

#[test]
fn operations_enforce_exact_control_fields() {
    for (name, frame) in vectors() {
        if frame.meta.get("op").and_then(Value::as_text) != Some("shared_mapping") {
            continue;
        }
        let op = operation(&frame.meta, &frame.opaque_payload);
        if name == "ambiguous_control" {
            assert_eq!(op.unwrap_err().code, "INVALID_ARGUMENT");
            continue;
        }
        assert_eq!(
            op.unwrap(),
            frame.meta["operation"].as_text().unwrap(),
            "{name}"
        );
        let mut meta = frame.meta;
        if meta["operation"].as_text() != Some("create") {
            assert!(operation(&meta, &Value::Bytes(vec![])).is_err());
        }
        meta.insert("protocol_version".into(), Value::from(2));
        assert_eq!(
            operation(&meta, &frame.opaque_payload).unwrap_err().code,
            "NOT_SUPPORTED"
        );
        meta.remove("protocol_version");
        assert!(operation(&meta, &frame.opaque_payload).is_err());
    }
}

#[test]
fn future_offers_are_distinct_from_malformed_offers() {
    let frames = vectors();
    assert!(reader(&frames["reader_offer"].meta).unwrap());
    assert!(!reader(&frames["legacy_hello"].meta).unwrap());
    let offer = |versions: Json, backends: Json| {
        let value = json!({"role":"reader","versions":versions,"backends":backends});
        reader(&Meta::from([(
            "shared_mapping".into(),
            Value::serialized(&value).unwrap(),
        )]))
    };
    let linux = json!(["linux-memfd"]);
    assert!(!offer(json!([2]), linux.clone()).unwrap());
    assert!(!offer(json!([1]), json!(["future"])).unwrap());
    assert!(offer(json!([2, 1]), linux.clone()).unwrap());
    for malformed in [
        json!([]),
        json!([1, 1]),
        json!([0]),
        json!([true]),
        json!([1.0]),
    ] {
        assert_eq!(
            offer(malformed, linux.clone()).unwrap_err().code,
            "INVALID_ARGUMENT"
        );
    }
    assert!(offer(json!([1]), json!(["linux-memfd", "linux-memfd"])).is_err());
}

#[test]
fn producer_cannot_expand_registered_actions() {
    let frames = vectors();
    let meta = &frames["producer_declaration"].meta;
    let granted = HashSet::from(["read".into()]);
    let mut schemes = BTreeMap::from([("fixture".into(), ("fixture/v1".into(), granted.clone()))]);
    assert_eq!(producer(meta, &schemes).unwrap()["fixture"], granted);
    schemes.get_mut("fixture").unwrap().1.clear();
    assert_eq!(
        producer(meta, &schemes).unwrap_err().code,
        "CONTRACT_MISMATCH"
    );
    schemes.clear();
    assert!(producer(meta, &schemes).is_err());
}

#[test]
fn quotas_require_both_object_and_byte_credit() {
    let mut usage = Usage::default();
    usage.add(8);
    assert!(usage.fits(4, 2, 12));
    assert!(!usage.fits(5, 2, 12));
    assert!(!usage.fits(1, 1, 12));
    assert!(!usage.fits(u64::MAX, 2, u64::MAX));
}
