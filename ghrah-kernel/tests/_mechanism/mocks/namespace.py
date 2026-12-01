# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""可信命名替身：只维护显式挂载，不承担内核对象表。"""


class NamespaceMock:
    def __init__(self):
        self.mounts: dict[str, dict] = {}

    def bind(self, arguments):
        path, target = arguments["path"], arguments["target"]
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("挂载路径必须为绝对路径")
        if not all(
            isinstance(target[key], str) and target[key] for key in ("scheme_id", "domain_id")
        ):
            raise ValueError("挂载必须指定方案和实例标识")
        self.mounts[path.rstrip("/")] = dict(target)
        return {"bound": True}

    def resolve(self, path):
        for mount in sorted(self.mounts, key=len, reverse=True):
            if path == mount or path.startswith(mount + "/"):
                return {"result": "redirect", **self.mounts[mount], "path": path[len(mount) :]}
        raise ValueError("路径没有挂载")
