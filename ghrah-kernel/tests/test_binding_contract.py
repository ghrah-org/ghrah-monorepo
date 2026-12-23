# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""绑定契约的值语义与旧监督器导入兼容性。"""

import pickle
from dataclasses import FrozenInstanceError, asdict, fields
from inspect import signature

import pytest

# 由抽离前的 ghrah_kernel.supervisor.ServiceBinding 使用 pickle 协议 4 生成。
_LEGACY = (
    b"\x80\x04\x95u\x00\x00\x00\x00\x00\x00\x00\x8c\x17ghrah_kernel.supervisor\x94"
    b"\x8c\x0eServiceBinding\x94\x93\x94)\x81\x94}\x94("
    b"\x8c\x04path\x94\x8c\x06/probe\x94\x8c\x06scheme\x94\x8c\x05probe\x94"
    b"\x8c\x05scope\x94\x8c\x02s1\x94\x8c\tnamespace\x94\x8c\x02n1\x94ub."
)
_VALUES = {"path": "/probe", "scheme": "probe", "scope": "s1", "namespace": "n1"}


def test_binding_has_one_type_and_preserves_value_semantics():
    from ghrah_kernel.binding_contract import ServiceBinding
    from ghrah_kernel.supervisor import ServiceBinding as LegacyBinding

    assert LegacyBinding is ServiceBinding
    assert tuple(signature(ServiceBinding).parameters) == tuple(_VALUES)
    assert [(f.name, f.type) for f in fields(ServiceBinding)] == [(k, str) for k in _VALUES]
    binding = ServiceBinding("/probe", "probe", "s1", "n1")
    legacy = LegacyBinding(**_VALUES)
    assert asdict(binding) == _VALUES
    assert binding == legacy and hash(binding) == hash(legacy)
    assert binding != LegacyBinding("/probe", "probe", "s1", "n2")
    with pytest.raises(FrozenInstanceError):
        binding.path = "/other"


def test_legacy_binding_pickle_resolves_to_contract():
    binding = pickle.loads(_LEGACY)
    from ghrah_kernel.binding_contract import ServiceBinding

    assert type(binding) is ServiceBinding
    assert binding == ServiceBinding(**_VALUES)
    assert pickle.loads(pickle.dumps(binding)) == binding
