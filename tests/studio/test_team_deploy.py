"""Offline release boundaries. Nothing connects to GitHub or Docker here."""

from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, call

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = spec_from_file_location("team_deploy", ROOT / "deploy/studio/team-deploy.py")
d = module_from_spec(spec)
spec.loader.exec_module(d)
SHA = "a" * 40
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64


def test_argument_rejected_before_root_actions(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["studio-deploy", "--branch"])
    with pytest.raises(d.Stop):
        d.main()


def test_fetch_pins_public_https_and_main(monkeypatch):
    git = Mock(side_effect=[b"", SHA.encode()])
    monkeypatch.setattr(d, "git", git)
    assert d.fetch() == SHA
    assert git.call_args_list[0].args[-2:] == (
        "https://github.com/filipp05/Multi-agent-builder.git",
        "+refs/heads/main:refs/remotes/origin/main",
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"head_sha": "f" * 40},
        {"path": "other.yml"},
        {"conclusion": "failure"},
        {"event": "pull_request"},
        {"head_branch": "other"},
        {"status": "queued"},
        {"repository": {"full_name": "other/project"}},
    ],
)
def test_exact_ci(monkeypatch, bad):
    run = dict(
        head_sha=SHA,
        event="push",
        head_branch="main",
        status="completed",
        path=d.WORKFLOW,
        conclusion="success",
        repository={"full_name": d.PROJECT},
    )
    rows = [] if bad == {} else [run | (bad or {})]
    response = BytesIO(json.dumps({"workflow_runs": rows}).encode())
    response.status = 200
    opener = Mock()
    opener.open.return_value = response
    monkeypatch.setattr(d, "build_opener", lambda *args: opener)
    if bad is None:
        d.check_ci(SHA)
    else:
        with pytest.raises(d.Stop):
            d.check_ci(SHA)
    req = opener.open.call_args.args[0]
    assert req.full_url.startswith("https://api.github.com/repos/" + d.PROJECT)
    assert "head_sha=" + SHA in req.full_url and not req.has_header("Authorization")


@pytest.mark.parametrize(
    "mode,path",
    [
        ("120000", "app/symlink"),
        ("160000", "app/submodule"),
        ("100644", "app/../../other"),
        ("100644", "deploy/studio/compose.yaml"),
        ("100644", "app/.env"),
        ("100644", "app/main.py"),
    ],
)
def test_bad_files_or_absent_studio(monkeypatch, mode, path):
    monkeypatch.setattr(d, "git", lambda *args: f"{mode} blob {SHA} 100\t{path}\0".encode())
    with pytest.raises(d.Stop):
        d.files(SHA)


def test_build_uses_frozen_support_files_and_isolated_smoke(monkeypatch, tmp_path):
    monkeypatch.setattr(d, "TRUST", ROOT)
    table = {name: name for name in (d.WORKFLOW, *d.REQUIREMENTS, "app/main.py")}
    monkeypatch.setattr(d, "files", lambda sha: table.copy())
    monkeypatch.setattr(d, "git", lambda *args: (ROOT / args[-1]).read_bytes())
    runner = Mock(side_effect=[None, NEW.encode(), None])
    monkeypatch.setattr(d, "run", runner)
    assert d.build(SHA, tmp_path) == NEW
    assert (tmp_path / "Dockerfile").read_bytes() == (ROOT / "Dockerfile").read_bytes()
    build = runner.call_args_list[0].args
    assert build[build.index("--target") + 1] == "base"
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert dockerfile.index(" AS base") < dockerfile.index(" AS test")
    assert dockerfile.strip().endswith("FROM base AS runtime")
    smoke = runner.call_args.args
    assert "--read-only" in smoke and "--cap-drop=ALL" in smoke
    assert smoke[smoke.index("--user") + 1] == "10001"
    assert smoke[smoke.index("--network") + 1] == "none"
    assert not {"--env-file", "-v", "--mount"} & set(smoke)
    monkeypatch.setattr(d, "git", lambda *args: b"changed")
    with pytest.raises(d.Stop):
        d.stage(SHA, tmp_path)


def test_main_moved_during_build(monkeypatch, tmp_path):
    monkeypatch.setattr(d, "BASE", tmp_path)
    for name in ("trusted", "build", "check_ci", "switch"):
        monkeypatch.setattr(d, name, Mock())
    monkeypatch.setattr(d, "fetch", Mock(side_effect=[SHA, "b" * 40]))
    with pytest.raises(d.Stop):
        d.deploy()
    d.switch.assert_not_called()


@pytest.mark.parametrize("rollback_failed", [False, True])
def test_failure_recreates_only_old_service(monkeypatch, rollback_failed):
    monkeypatch.setattr(d, "current", Mock(side_effect=[OLD, OLD]))
    monkeypatch.setattr(d, "run", Mock())
    monkeypatch.setattr(
        d,
        "compose",
        Mock(side_effect=[RuntimeError(), RuntimeError() if rollback_failed else None]),
    )
    with pytest.raises(d.Stop, match="администратора" if rollback_failed else "восстановлен"):
        d.switch(NEW)
    assert d.run.call_args_list == [
        call(d.DOCKER, "tag", OLD, d.IMAGE + ":previous"),
        call(d.DOCKER, "tag", NEW, d.LATEST),
        call(d.DOCKER, "tag", OLD, d.LATEST),
    ]
    assert len(d.compose.call_args_list) == 2
    for cmd in d.compose.call_args_list:
        assert cmd.args[-1] == "renovation" and {"--no-deps", "--no-build", "--wait"} <= set(
            cmd.args
        )


def test_smoke_program_against_local_app(tmp_path):
    subprocess.run(
        [sys.executable, "-B", "-c", d.SMOKE],
        check=True,
        cwd=ROOT,
        timeout=30,
        env={
            "MODEL_PROVIDER": "openai",
            "MODEL_BUDGET_USD": "0",
            "RENOVATION_DATA_DIR": str(tmp_path),
        },
    )
