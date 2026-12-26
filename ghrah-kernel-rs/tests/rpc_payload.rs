//! 共同样例与运行时的引用检查、等待回执编码。运行时协商及实际交接由进程对照另验。
use ciborium::Value;
use ghrah_kernel_rs::framing::{Frame, MAX_FRAME_BYTES, Meta, encode};
use ghrah_kernel_rs::{
    framing::decode,
    rpc_payload::{encode_wait, reference_error},
};
use serde_json::{Value as Json, json};

macro_rules! asset {
    ($file:literal) => {
        serde_json::from_str::<Json>(include_str!(concat!(
            "../../contracts/kernel/rpc-payload/v1/",
            $file
        )))
        .unwrap()
    };
}

fn compatible(offer: &Json, role: &str, spec: &Json) -> bool {
    offer["role"] == role
        && offer["versions"]
            .as_array()
            .is_some_and(|v| v.contains(&spec["version"]))
        && offer["backends"]
            .as_array()
            .is_some_and(|v| v.contains(&spec["backend"]))
}

#[test]
fn budget_negotiation_is_per_action_and_grants_no_mapping() {
    let spec = asset!("contract.json");
    let vectors = asset!("e1-vectors.json");
    let cases = asset!("cases.json");
    assert_eq!(spec["frame_bytes"], MAX_FRAME_BYTES);
    assert_eq!(spec["max_sequence"], u64::MAX.to_string());
    assert_eq!(spec["mapped_directions"], json!([]));
    for (key, field) in [
        ("budget hello", "caller"),
        ("provider actions", "provider"),
        ("hello selection", "selection"),
        ("handle budgets", "handle"),
        ("result hint", "provider_hint"),
    ] {
        assert_eq!(
            vectors[key]["envelope"]["meta"]["rpc_payload"], spec[field],
            "{key}"
        );
    }
    let scenarios = cases["negotiation"].as_array().unwrap();
    assert_eq!(scenarios.len(), 7);
    for case in scenarios {
        let caller = &vectors[case["caller"].as_str().unwrap()]["envelope"]["meta"]["rpc_payload"];
        let provider = case["provider"]
            .as_str()
            .map(|key| &vectors[key]["envelope"]["meta"]["rpc_payload"])
            .unwrap_or(&Json::Null);
        let mut directions = Vec::new();
        if compatible(caller, "caller", &spec) && compatible(provider, "provider", &spec) {
            let action = case["action"].as_str().unwrap();
            if let Some(enabled) = provider["actions"]["probe"][action].as_array() {
                directions.extend(
                    caller["directions"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .filter(|d| enabled.contains(d)),
                );
            }
        }
        assert_eq!(json!(directions), case["directions"], "{case}");
    }
}

#[test]
fn references_are_exclusive_and_bound_to_direction_and_generation() {
    let spec = asset!("contract.json");
    let vectors = asset!("e1-vectors.json");
    let cases = asset!("cases.json");
    let references = cases["references"].as_object().unwrap();
    assert_eq!(references.len(), 9);
    for (name, case) in references {
        let hex = vectors[name]["frame"].as_str().unwrap();
        let bytes: Vec<_> = (8..hex.len())
            .step_by(2)
            .map(|n| u8::from_str_radix(&hex[n..n + 2], 16).unwrap())
            .collect();
        let envelope = decode(&bytes).unwrap();
        let generation = case["allowed"]
            .as_bool()
            .unwrap()
            .then(|| spec["selection"]["admission_generation"].as_str().unwrap());
        assert_eq!(
            json!(reference_error(
                &envelope,
                case["direction"].as_str().unwrap(),
                generation
            )),
            case["error"],
            "{name}"
        );
    }
    // 最后一跳超限不能覆盖派发与执行事实。
    let failed = &vectors["delivery failed"]["envelope"];
    let base: Json = serde_json::from_str(include_str!(
        "../../ghrah-kernel/tests/fixtures/mechanism-e1-interop.json"
    ))
    .unwrap();
    for receipt in [failed, &base["wait result too large"]["envelope"]] {
        assert!(receipt["opaque_payload"].is_null() && receipt["error"].is_null());
        let meta = &receipt["meta"];
        assert_eq!(meta["settlement_state"], "COMPLETED");
        assert_eq!(meta["dispatch_fact"], "DISPATCHED");
        assert_eq!(meta["delivery_status"], "MESSAGE_TOO_LARGE");
        assert_eq!(meta["effect_evidence"], "PROVIDER_REPORTED_EFFECT");
    }
}

#[test]
fn cbor_byte_strings_and_frame_limit_are_measured_separately() {
    let cases = asset!("cases.json");
    let sizes = cases["sizes"].as_array().unwrap();
    assert_eq!(sizes.len(), 10);
    for case in sizes {
        let length = usize::try_from(case["length"].as_u64().unwrap()).unwrap();
        let mut bytes = Vec::new();
        ciborium::into_writer(&Value::Bytes(vec![0; length]), &mut bytes).unwrap();
        assert_eq!(case["bytes"], bytes.len(), "{case}");
    }
    let mut frame = Frame::new("request", u64::MAX, Meta::new(), Value::Null);
    frame
        .meta
        .insert("action".into(), Value::Text("中文".into()));
    // 临界正文的 CBOR 字节串头占三字节，空值占一字节。
    let boundary = MAX_FRAME_BYTES - (encode(&frame).unwrap().len() - 4) - 2;
    for n in [boundary - 1, boundary, boundary + 1] {
        frame.opaque_payload = Value::Bytes(vec![0; n]);
        if n <= boundary {
            assert_eq!(
                encode(&frame).unwrap().len() - 4,
                MAX_FRAME_BYTES - (boundary - n)
            );
        } else {
            assert_eq!(encode(&frame).unwrap_err().code, "MESSAGE_TOO_LARGE");
        }
    }
}

#[test]
fn two_hop_choices_keep_the_legacy_second_hop_check() {
    let cases = asset!("cases.json");
    let choices = cases["choices"].as_array().unwrap();
    assert_eq!(choices.len(), 7);
    for case in choices {
        let size = case["size"].as_i64().unwrap();
        let first = case["first"].as_i64().unwrap();
        let second = case["second"].as_i64().unwrap();
        let choice = if size <= first.min(second) {
            "inline"
        } else if case["mapped"].as_bool().unwrap() {
            "reference"
        } else if size > first {
            "MESSAGE_TOO_LARGE"
        } else {
            "check_next"
        };
        assert_eq!(case["expected"], choice, "{case}");
    }
}

#[test]
fn request_and_result_examples_bind_one_version_to_one_invocation() {
    let spec = asset!("contract.json");
    let request = asset!("requests.json");
    let result = asset!("results.json");
    for (sample, key, direction) in [
        (&request, "dispatch", "request"),
        (&result, "wait", "result"),
    ] {
        assert_eq!(sample["required"], json!(["shared_mapping", "rpc_payload"]));
        assert_eq!(sample["mapped_directions"], json!([direction]));
        assert_eq!(sample["extension"], format!("rpc_{direction}s_v1"));
        assert_eq!(sample["backend"], spec["backend"]);
        let reference = &sample[key]["rpc_payload_ref"];
        assert_eq!(reference["direction"], direction);
        assert_eq!(
            reference["length"],
            sample["body_utf8"].as_str().unwrap().len()
        );
        assert_eq!(
            reference["admission_generation"],
            spec["selection"]["admission_generation"]
        );
        assert_eq!(reference["version"], spec["version"]);
    }
    let dispatch = &request["dispatch"];
    let wait = &result["wait"];
    for (item, operation) in [
        (&request["reserve"], "rpc_reserve"),
        (&request["commit"], "rpc_commit"),
        (&request["query"], "rpc_query"),
        (&result["claim"], "rpc_result"),
    ] {
        assert_eq!(item["op"], "shared_mapping");
        assert_eq!(item["protocol_version"], 1);
        assert_eq!(item["operation"], operation);
    }
    assert_eq!(
        request["reserve"]["length"],
        dispatch["rpc_payload_ref"]["length"]
    );
    for key in ["commit", "query"] {
        assert_eq!(request[key]["invocation"], dispatch["invocation_id"]);
        assert_eq!(
            request[key]["reference"],
            dispatch["rpc_payload_ref"]["reference"]
        );
    }
    assert_eq!(request["returned"]["op"], "rpc_return");
    assert_eq!(
        request["returned"]["invocation_id"],
        dispatch["invocation_id"]
    );
    assert_eq!(
        request["returned"]["reference"],
        dispatch["rpc_payload_ref"]["reference"]
    );
    assert_eq!(
        result["claim"]["reference"],
        wait["rpc_payload_ref"]["reference"]
    );
    assert_eq!(result["claim"]["invocation"], wait["invocation_id"]);
    assert_eq!(result["discard"]["op"], "release_result");
    assert_eq!(result["discard"]["invocation_id"], wait["invocation_id"]);
    assert_eq!(
        result["provider_failure"]["rpc_result_error"],
        "MAPPING_QUOTA_EXCEEDED"
    );
    assert_eq!(result["automatic_replay"], false);
}

fn receipt(status: &str, code: &str, message: &str) -> Frame {
    let meta = json!({
        "invocation_id":"invocation:1234", "settlement_state":"TIMED_OUT",
        "dispatch_fact":"DISPATCHED", "effect_evidence":"UNKNOWN",
        "policy_action_required": true, "delivery_status":status,
        "call_error":{"code":code, "message":message},
        "target":{"kind":"invocation","reference":"invocation:1234"}
    });
    Frame::new(
        "response",
        u64::MAX,
        serde_json::from_value(meta).unwrap(),
        Value::Null,
    )
}

#[test]
fn wait_uses_actual_frame_size_and_only_compacts_this_delivery() {
    let mut frame = receipt("DELIVERED", "TIMED_OUT", "超时，效果未知");
    let limit = MAX_FRAME_BYTES - (encode(&frame).unwrap().len() - 4) - 2;
    for size in [limit - 1, limit, limit + 1] {
        frame.opaque_payload = Value::Bytes(vec![1; size]);
        let original = encode(&frame);
        let bytes = encode_wait(frame).unwrap();
        if size <= limit {
            assert_eq!(bytes, original.unwrap());
            assert_eq!(bytes.len() - 4, MAX_FRAME_BYTES - (limit - size));
        } else {
            let compact = decode(&bytes[4..]).unwrap();
            assert_eq!(
                compact.meta,
                receipt("MESSAGE_TOO_LARGE", "TIMED_OUT", "超时，效果未知").meta
            );
            assert_eq!(compact.opaque_payload, Value::Null);
            assert!(compact.error.is_none());
        }
        frame = receipt("DELIVERED", "TIMED_OUT", "超时，效果未知");
    }
    frame.opaque_payload = Value::Bytes(vec![1; limit + 1]);
    frame.meta.remove("target");
    assert_eq!(encode(&frame).unwrap(), encode_wait(frame).unwrap());
}

#[test]
fn wait_bounds_provider_errors_and_keeps_existing_denials() {
    let huge = "长".repeat(22000);
    for status in ["REVOKED", "STALE_REFERENCE", "DELIVERED"] {
        for (code, message, expected) in [
            ("TIMED_OUT", huge.as_str(), "TIMED_OUT"),
            (huge.as_str(), "超时", "MESSAGE_TOO_LARGE"),
        ] {
            let mut frame = receipt(status, code, message);
            frame.meta.insert("rpc_payload_ref".into(), Value::Null);
            let bytes = encode_wait(frame).unwrap();
            let result = decode(&bytes[4..]).unwrap();
            let delivery = if status == "DELIVERED" {
                "MESSAGE_TOO_LARGE"
            } else {
                status
            };
            assert_eq!(
                result.meta,
                receipt(delivery, expected, "错误详情超出消息上限").meta
            );
            assert_eq!(result.req_id, u64::MAX);
            assert!(result.error.is_none());
        }
    }
}
