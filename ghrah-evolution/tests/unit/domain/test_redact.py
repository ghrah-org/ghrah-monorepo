"""脱敏规则只保留占位符和计数，不泄露原文。"""

from ghrah_evolution.domain.redact import redact_item, redact_text


def test_redacts_all_supported_secret_categories_without_original_values() -> None:
    private_key = "-----BEGIN " + "PRIVATE KEY-----\nabc123\n-----END PRIVATE KEY-----"
    text = (
        f"{private_key} Bearer abcdefghijk sk-secretvalue123456 "
        "https://alice:hunter2@example.test/path?token=querysecret&x=1 "
        'password="hunter3" api_key=plainsecret'
    )
    redacted, counts = redact_text(text)
    assert counts == {
        "private_key": 1,
        "bearer_token": 1,
        "api_key": 1,
        "url_userinfo": 1,
        "url_token": 1,
        "credential": 2,
    }
    for secret in ("hunter2", "querysecret", "hunter3", "plainsecret", "abc123", "sk-secret"):
        assert secret not in redacted
    assert "[REDACTED:private_key]" in redacted
    assert "https://[REDACTED:url_userinfo]@example.test/path" in redacted
    assert "token=[REDACTED:url_token]" in redacted


def test_ordinary_text_is_unchanged_and_item_values_are_recursively_cleaned() -> None:
    unchanged, counts = redact_text("以后回答必须简洁；不要编造事实。")
    assert unchanged == "以后回答必须简洁；不要编造事实。"
    assert counts == {}
    outcome = redact_item({"seq": 3, "kind": "message", "text": {"nested": "Bearer abcdefghijk"}})
    assert outcome.value["seq"] == 3
    assert outcome.total == 1
    assert outcome.counts == {"bearer_token": 1}
    assert "abcdefghijk" not in str(outcome.value)
