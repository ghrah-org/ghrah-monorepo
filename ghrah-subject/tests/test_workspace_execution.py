import os
import shlex
from time import time
from uuid import uuid4

import pytest
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.workspace_effects import WorkspaceEffects, shell_result
from ghrah_subject.workspace_runs import WorkspaceRuns
from ghrah_subject.workspaces import Workspaces


async def test_workspace_sandbox_and_approved_execution(tmp_path):
    data = tmp_path / "data"
    with open_database(data / "subject.sqlite3") as db:
        projects = Projects(db)
        primary = projects.create("observer", request_id="one", name="甲").value["project_id"]
        foreign = projects.create("observer", request_id="two", name="乙").value["project_id"]
        workspaces = Workspaces(db, [str(data)])
        runs = WorkspaceRuns(workspaces)
        effects = WorkspaceEffects(runs, timeout=4)
        source, private, alternate = (
            tmp_path / name for name in ("source", "foreign", "alternate")
        )
        cwd, output = source / "work", source / "work" / "out"
        output.mkdir(parents=True)
        private.mkdir()
        alternate.mkdir()
        (cwd / "input").write_text("visible")
        (private / "secret").write_text("private")
        (cwd / "link").symlink_to(private / "secret")

        def mount(project, path, number):
            return workspaces.attach(
                "observer",
                project_id=project,
                request_id=path.name,
                expected_revision=number,
                name=path.name,
                path=str(path),
            ).value

        first = mount(primary, source, 0)
        second = mount(primary, alternate, 1)
        other = mount(foreign, private, 0)
        with pytest.raises(SubjectError, match="受保护"):
            mount(primary, data, 2)

        agent = uuid4().hex
        identity = {"project_id": primary, "agent_id": agent, "instance_id": uuid4().hex}
        binding = {"project_id": primary, "agent_id": agent}

        def configure(writes, number, selected=first["workspace_id"]):
            override = {"workspace_id": selected}
            if selected == first["workspace_id"]:
                override["subpath"] = "work"
            return runs.configure(
                **binding,
                expected_revision=number,
                read_roots=[str(source), str(alternate)],
                write_roots=list(map(str, writes)),
                override=override,
            ).value

        with pytest.raises(SubjectError, match="工作挂载不可用"):
            configure([], 2, other["workspace_id"])
        with pytest.raises(SubjectError, match="超出项目挂载"):
            configure([private], 2)
        inherited = runs.get(**binding)
        assert inherited["next_start"] == str(source) and inherited["current"] is None
        configured = configure([], 2)
        effects.prepare("trusted", **identity)
        assert runs.get(**binding)["current"] == str(cwd)
        with pytest.raises(SubjectError, match="运行绑定已失效"):
            effects.prepare("different", **identity)
        with pytest.raises(SubjectError, match="其他 Project"):
            effects.prepare("trusted", **{**identity, "project_id": foreign})
        content = effects.read_file_tool(
            "trusted", **identity, member="read_file", arguments={"file_path": "input"}
        )
        assert content["content"] == "visible"

        def prepare(command, **options):
            return effects.preview("trusted", **identity, command=command, **options)

        async def execute(command, *, plan_id=None, expires_at=None, **options):
            if plan_id is None:
                plan = prepare(command, **options)
                assert plan["decision"] == "allow", plan
                plan_id = plan["plan_id"]
            call_id = uuid4().hex
            result = await effects.execute(
                "trusted",
                **identity,
                command=command,
                call_id=call_id,
                plan_id=plan_id,
                expires_at=int(time()) + 60 if expires_at is None else expires_at,
                **options,
            )
            assert result.reported_effect == "EFFECT_OCCURRED"
            assert result.value["call_id"] == call_id
            return shell_result(command, result.value)

        preview = prepare("pwd")
        require_sandbox = os.environ.get("GHRAH_REQUIRE_BUBBLEWRAP")
        if not require_sandbox and preview.get("reason", {}).get("code") == "SANDBOX_UNAVAILABLE":
            pytest.skip("Bubblewrap 不可用")
        assert preview["decision"] == "allow" and preview["write_roots"] == []
        assert preview["cwd"] == str(cwd)
        assert "revision" not in preview
        assert prepare("pwd", working_dir=str(private))["decision"] == "deny"
        try:
            readonly = await execute(
                f"cat input && ! cat {shlex.quote(str(private / 'secret'))} && ! cat link "
                "&& ! touch out/forbidden && ! sh -c 'touch blocked' && touch /tmp/sandbox"
            )
        except ProviderFault as exc:
            if (
                not require_sandbox
                and exc.code == "SANDBOX_START_FAILED"
                and any(
                    reason in str(exc)
                    for reason in (
                        "NETLINK_ROUTE",
                        "No permissions to create a new namespace",
                        "Creating new namespace failed: Operation not permitted",
                    )
                )
            ):
                pytest.skip(str(exc))
            raise
        assert readonly["exit_code"] == 0 and readonly["stdout"] == "visible", readonly
        actual = readonly["receipt"]["actual"]
        assert readonly["receipt"]["started"] and readonly["receipt"]["outcome"] == "completed"
        assert actual["read_roots"] == preview["read_roots"]
        assert actual["write_roots"] == []
        assert not (cwd / "blocked").exists() and not (output / "forbidden").exists()
        assert (await execute("test ! -e /tmp/sandbox"))["exit_code"] == 0

        updated = configure([output], configured["revision"])
        writable = prepare("pwd", working_dir="out")
        assert writable["write_roots"] == [str(output)]
        ok = await execute(
            "printf yes > result; ! touch ../outside; ! touch ../../root", working_dir="out"
        )
        assert ok["receipt"]["actual"]["cwd"] == str(output)
        assert ok["receipt"]["actual"]["write_roots"] == [str(output)]
        assert "revision" not in ok["receipt"]
        assert (output / "result").read_text() == "yes"
        assert not (cwd / "outside").exists() and not (source / "root").exists()

        command = "printf yes > durable"
        durable = prepare(command, working_dir="out")
        for actual, expires_at, code in (
            ("printf no > durable", int(time()) + 60, "WORKSPACE_PLAN_CHANGED"),
            (command, 1, "APPROVAL_EXPIRED"),
        ):
            with pytest.raises(ProviderFault) as rejected:
                await execute(
                    actual, working_dir="out", plan_id=durable["plan_id"], expires_at=expires_at
                )
            assert (rejected.value.code, rejected.value.effect) == (code, "NO_EFFECT")
        assert not (output / "durable").exists()
        failed = await execute("exit 7")
        assert failed["exit_code"] == 7 and failed["receipt"]["outcome"] == "command_failed"
        timed = await execute("sleep 30 & wait")
        assert timed["timed_out"] and timed["receipt"]["outcome"] == "timed_out", timed
        assert timed["receipt"]["actual"]["write_roots"] == [str(output)]

        stale = prepare("touch out/unapproved")
        configure([], updated["revision"])
        with pytest.raises(ProviderFault) as rejected:
            await execute("touch out/unapproved", plan_id=stale["plan_id"])
        assert (rejected.value.code, rejected.value.effect) == (
            "WORKSPACE_PLAN_CHANGED",
            "NO_EFFECT",
        )
        assert not (output / "unapproved").exists()

        nested = source / "foreign-private"
        nested.mkdir()
        plan = prepare("cat input")
        mount(foreign, nested, 1)
        # 同项目其他挂载改名和其他项目新增挂载都不影响本次 Shell 的实际范围。
        workspaces.update(
            project_id=primary,
            workspace_id=second["workspace_id"],
            expected_revision=runs.get(**binding)["revision"],
            name="备用工作区",
        )
        assert prepare("cat input")["plan_id"] == plan["plan_id"]
        assert (await execute("cat input", plan_id=plan["plan_id"]))["stdout"] == "visible"
        assert prepare("pwd", working_dir=str(alternate))["decision"] == "deny"

        current = runs.get(**binding)
        changed = configure([], current["revision"], second["workspace_id"])
        assert changed["current"] == str(cwd) and changed["next_start"] == str(alternate)
        await effects.withdraw(identity)
        assert runs.get(**binding)["current"] is None
        effects.prepare("trusted", **{**identity, "instance_id": uuid4().hex})
        assert runs.get(**binding)["current"] == str(alternate)
