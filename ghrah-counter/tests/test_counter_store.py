# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""计数文件写入结果与效果事实。"""

import os

import pytest
from ghrah_counter.store import CounterStore
from ghrah_kernel.provider import ProviderFault


def fail(*_args):
    raise OSError("模拟磁盘写入失败")


def test_replace_failure_preserves_existing_value(tmp_path, monkeypatch):
    store = CounterStore(tmp_path)
    with store.own():
        assert store.increment() == 1
        monkeypatch.setattr(os, "replace", fail)
        with pytest.raises(ProviderFault) as failure:
            store.increment()
        assert failure.value.effect == "NO_EFFECT"
        assert store.read() == 1
        assert list(tmp_path.glob(".counter-*")) == []


def test_directory_sync_failure_exposes_unknown_effect(tmp_path, monkeypatch):
    store = CounterStore(tmp_path)
    original = os.fsync

    def sync(descriptor):
        if store.path.exists():
            fail()
        original(descriptor)

    with store.own():
        monkeypatch.setattr(os, "fsync", sync)
        with pytest.raises(ProviderFault) as failure:
            store.increment()
        assert failure.value.effect == "UNKNOWN"
        assert store.read() == 1
