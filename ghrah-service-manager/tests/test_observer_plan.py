# SPDX-License-Identifier: Apache-2.0
"""核对受管上传声明的启动预检与配置投影。"""

from unittest.mock import Mock

import pytest
from ghrah_service_manager.manifest import LIFECYCLE_CONTRACT
from ghrah_service_manager.observer_plan import REGISTRY, install_publications


def test_reject_upload_timeout_before_publishing_either_side(tmp_path):
    providers = {
        "source": {
            "requires_ready": [],
            "schemes": {"life": {"contract": LIFECYCLE_CONTRACT, "actions": ["publish_ui"]}},
        },
        "observer": {
            "bindings": {"root": {"scheme": "registry", "path": "/observer"}},
            "schemes": {
                "life": {"contract": LIFECYCLE_CONTRACT, "actions": ["admit", "withdraw"]},
                "registry": {"contract": REGISTRY, "actions": ["register"]},
            },
        },
    }
    route = {"method": "POST", "path": "/api/file", "action": "begin", "timeout_ms": 1500}
    upload = {"append": "append", "finish": "finish", "abort": "abort", "max_bytes": 32}
    descriptor = {
        "component": "source",
        "node": "demo",
        "module": "demo.js",
        "slots": [],
        "target": "/demo",
        "routes": [route | {"upload": upload}],
    }
    entries = {
        "source": {
            "target": "observer",
            "binding": "root",
            "assets": "assets",
            "descriptor": descriptor,
        }
    }
    settings = {"observer": {}}
    files = Mock()
    with pytest.raises(ValueError, match="timeout_ms"):
        install_publications(entries, providers, settings, files)
    assert "observer_publication" not in providers["source"]
    assert "observer_publications" not in providers["observer"]
    files.path.assert_not_called()

    module = tmp_path / "demo.js"
    module.touch()
    files.path.side_effect = [tmp_path, module]
    descriptor["routes"][0].pop("timeout_ms")
    descriptor["routes"].append(route | {"path": "/api/ordinary", "action": "save"})
    install_publications(entries, providers, settings, files)
    assert providers["source"]["observer_publication"]["descriptor"] == descriptor
    assert providers["observer"]["observer_publications"]["source"] == descriptor
