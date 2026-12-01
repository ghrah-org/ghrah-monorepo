# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Project 数据根内的 Workspace 挂载配置。"""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Literal

from ghrah.protocol.payloads.project import WorkspaceMountSchema
from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from ghrah.subject.project.models import ProjectRecord
    from ghrah.subject.project.paths import ProjectPaths


class MountedWorkspace(WorkspaceMountSchema):
    model_config = ConfigDict(extra="forbid", frozen=True)

    locator: str


class ProjectWorkspaceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    project_id: str
    mounts: list[MountedWorkspace] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_mounts(self) -> ProjectWorkspaceConfig:
        if len({mount.workspace_id for mount in self.mounts}) != len(self.mounts):
            raise ValueError("Workspace IDs must be unique within a Project")
        if sum(mount.default_for_agents for mount in self.mounts) > 1:
            raise ValueError("A Project can have at most one default Workspace")
        return self


class ProjectWorkspaceStore:
    """以已认领的 Project 数据根定位配置，原子发布完整快照。"""

    @staticmethod
    def _path(paths: ProjectPaths) -> Path:
        return paths.root / ".ghrah-workspaces.json"

    @classmethod
    def read(cls, paths: ProjectPaths, project_id: str) -> ProjectWorkspaceConfig | None:
        path = cls._path(paths)
        if path.is_symlink():
            raise ValueError("Workspace config must be inside the Project data root")
        if not path.exists():
            return None
        paths.validate_owner(project_id)
        raw = path.read_bytes()
        config = ProjectWorkspaceConfig.model_validate_json(raw)
        if config.project_id != project_id:
            raise ValueError("Workspace config owner mismatch")
        return config

    @classmethod
    def read_project(cls, project: ProjectRecord) -> ProjectWorkspaceConfig | None:
        """经项目数据根定位 Workspace 自己的配置。"""
        from ghrah.subject.project.paths import ProjectPaths

        if not project.project_root_locator:
            return None
        return cls.read(ProjectPaths.from_locator(project.project_root_locator), project.project_id)

    def initialize(
        self, paths: ProjectPaths, project_id: str, mounts: list[MountedWorkspace]
    ) -> bool:
        """仅在缺少配置时初始化，保留此前已切换的配置。"""
        if self.read(paths, project_id) is not None:
            return False
        paths.validate_owner(project_id)
        config = ProjectWorkspaceConfig(project_id=project_id, mounts=mounts)
        path = self._path(paths)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(config.model_dump_json(indent=2).encode() + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    return False
                if os.name == "posix":
                    try:
                        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                        try:
                            os.fsync(descriptor)
                        finally:
                            os.close(descriptor)
                    except OSError:
                        path.unlink()
                        raise
            finally:
                temporary.unlink(missing_ok=True)
        return True

    def rollback_initialize(self, paths: ProjectPaths, project_id: str) -> None:
        paths.validate_owner(project_id)
        self._path(paths).unlink(missing_ok=True)
