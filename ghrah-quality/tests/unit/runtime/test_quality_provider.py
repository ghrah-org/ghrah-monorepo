"""质检 Provider 纯分发与效果证据测试。"""

from __future__ import annotations

from pathlib import Path

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_quality.app import InspectionService
from ghrah_quality.domain.models import sha256_digest
from ghrah_quality.ports import SystemClock, Uuid7Store
from ghrah_quality.runtime.provider import invoke_quality, open_quality_resource
from ghrah_quality.runtime.store import QualityStore

BODY = {
    "idempotency_key": "provider_demo_001",
    "subject": {
        "kind": "ability_candidate",
        "id": "cand_provider_001",
        "digest": sha256_digest({"candidate": "provider"}),
    },
    "policy_id": "structure.v1",
}


def test_provider_effect_and_errors(tmp_path: Path):
    store = QualityStore(tmp_path / "provider.sqlite3")
    store.initialize()
    service = InspectionService(store, SystemClock(), Uuid7Store())
    opened = open_quality_resource("/")
    assert "inspection_submit" in opened["actions"]
    submitted = invoke_quality(service, "inspection_submit", BODY)
    assert submitted.effect == "EFFECT_OCCURRED" and submitted.value["created"] is True
    listed = invoke_quality(service, "inspection_list", {"limit": 1})
    assert listed.effect == "NO_EFFECT"
    assert invoke_quality(service, "policy_list", {}).value["items"]
    with pytest.raises(ProviderFault) as unknown:
        invoke_quality(service, "not_a_real_action", {})
    assert unknown.value.code == "UNKNOWN_ACTION" and unknown.value.effect == "NO_EFFECT"
    with pytest.raises(ProviderFault) as invalid:
        invoke_quality(service, "inspection_submit", {"idempotency_key": "short"})
    assert invalid.value.code == "INVALID_ARGUMENT" and invalid.value.effect == "NO_EFFECT"
