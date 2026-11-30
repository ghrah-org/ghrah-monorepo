# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Python 与 Zod 使用同一份权限策略正反例。"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghrah.protocol.permission_control import PermissionPolicy
from ghrah.protocol.views.core import AgentConfigPatch

_CASES = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "ghrah-observer-webui/packages/protocol/src/__fixtures__/permission-policy.json"
    ).read_text()
)


@pytest.mark.parametrize("policy", _CASES["valid"])
def test_valid_policy(policy):
    assert PermissionPolicy.model_validate(policy).mode


@pytest.mark.parametrize("policy", _CASES["invalid"])
def test_invalid_policy(policy):
    with pytest.raises(ValidationError):
        PermissionPolicy.model_validate(policy)


def test_model_patch_preserves_omitted_fields():
    patch = {"kind": "model", "expected_revision": 2, "model": {"model_overrides": None}}
    assert AgentConfigPatch.model_validate(patch).model_dump(exclude_unset=True) == patch
    for invalid in ({**patch, "model": {}}, {**patch, "policy": {}}):
        with pytest.raises(ValidationError):
            AgentConfigPatch.model_validate(invalid)
