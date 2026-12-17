#!/usr/bin/python3 -I
"""Root-installed, argument-free application deployer for the team's staging server."""

import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

BASE = Path("/opt/renovation")
REPO = BASE / "repository"
TRUST = BASE / "releases/studio-01"
COMPOSE = TRUST / "deploy/studio/compose.yaml"
SETTINGS = Path("/etc/renovation-studio/compose.env")
PROJECT = "filipp05/Multi-agent-builder"
REMOTE = f"https://github.com/{PROJECT}.git"
WORKFLOW = ".github/workflows/contracts.yml"
REQUIREMENTS = ("requirements-app.txt", "requirements-contracts.txt", "requirements-dev.txt")
IMAGE = "renovation-studio-renovation"
LATEST = IMAGE + ":latest"
DOCKER = "/usr/bin/docker"
ENV = {
    "HOME": "/root",
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_ALLOW_PROTOCOL": "https",
}
SHA = r"[0-9a-f]{40}"
SMOKE = """
from fastapi.testclient import TestClient
import os
os.environ['RENOVATION_MCP_SECRET'] = 'offline-smoke-test-' * 3
from app.main import app
with TestClient(app, headers={'X-Service-Key': os.environ['RENOVATION_MCP_SECRET'],
                              'X-User-ID': 'smoke', 'X-Studio-User': 'smoke'}) as c:
    assert c.get('/health').json()['status'] == 'ok'
    assert c.get('/studio').status_code == 200
    assert c.get('/studio/api').status_code == 200
    assert c.get('/studio/assets/room.js').status_code == 200
    r = c.post('/mcp', json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
    assert 'show_room' in {x['name'] for x in r.json()['result']['tools']}
"""


class Stop(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Stop(reason)


def trusted(path, directory=False):
    for p in (path, *path.parents):
        meta = p.lstat()
        expected = stat.S_ISDIR if p != path or directory else stat.S_ISREG
        require(
            expected(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022,
            "Неверный владелец, права или тип файла установки.",
        )


def run(*cmd, timeout=60, capture=True):
    # No shell, inherited file descriptors, TTY input or raw subprocess diagnostics.
    result = subprocess.run(
        cmd,
        check=True,
        cwd=TRUST,
        env=ENV,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        timeout=timeout,
    )
    return result.stdout


def git(*args):
    return run(
        "/usr/bin/git",
        "-C",
        str(REPO),
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "http.followRedirects=false",
        "--no-replace-objects",
        *args,
    )


def fetch():
    git(
        "fetch",
        "--no-tags",
        "--no-recurse-submodules",
        REMOTE,
        "+refs/heads/main:refs/remotes/origin/main",
    )
    sha = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}").decode().strip()
    require(re.fullmatch(SHA, sha), "Не удалось определить SHA main.")
    return sha


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_ci(sha):
    url = (
        f"https://api.github.com/repos/{PROJECT}/actions/workflows/contracts.yml/runs"
        f"?branch=main&event=push&head_sha={sha}&per_page=1"
    )
    request = Request(
        url, headers={"User-Agent": "studio-deploy", "Accept": "application/vnd.github+json"}
    )
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=12) as response:
        require(response.status == 200, "GitHub Actions недоступен.")
        runs = json.loads(response.read(512_000))["workflow_runs"]
    expected = {
        "event": "push",
        "head_branch": "main",
        "head_sha": sha,
        "path": WORKFLOW,
        "status": "completed",
        "conclusion": "success",
    }
    require(
        len(runs) == 1
        and all(runs[0].get(k) == v for k, v in expected.items())
        and runs[0]["repository"]["full_name"].lower() == PROJECT.lower(),
        "Нет успешной проверки contracts.yml для последнего push в main.",
    )


def files(sha):
    # Read plain Git blobs. Never checkout, extract an archive, or run filters/hooks.
    tree = git("ls-tree", "-rlz", sha, "--", "app", "contracts", WORKFLOW, *REQUIREMENTS)
    total = 0
    table = {}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        metadata, raw = entry.split(b"\t", 1)
        mode, kind, oid, size = metadata.decode().split()
        name = raw.decode("ascii")
        require(
            mode in {"100644", "100755"}
            and kind == "blob"
            and re.fullmatch(SHA, oid)
            and (
                name in (WORKFLOW, *REQUIREMENTS)
                or re.fullmatch(r"(?:app|contracts)(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+", name)
            ),
            "В дереве есть недопустимый путь, ссылка или подмодуль.",
        )
        total += int(size)
        require(total <= 64 * 1024**2 and len(table) < 2000, "Превышен размер релиза.")
        table[name] = oid
    require(
        {"app/main.py", "app/studio/api.py", "app/studio/web/studio.html", WORKFLOW, *REQUIREMENTS}
        <= table.keys(),
        "В main нет полного приложения Studio или CI.",
    )
    return table


def stage(sha, folder):
    table = files(sha)
    for name in (WORKFLOW, *REQUIREMENTS):
        require(
            (TRUST / name).read_bytes() == git("cat-file", "blob", table.pop(name)),
            "Изменились зависимости или CI. Требуется проверка администратора.",
        )
    for name in ("Dockerfile", *REQUIREMENTS):
        (folder / name).write_bytes((TRUST / name).read_bytes())
        (folder / name).chmod(0o644)
    for name, oid in table.items():
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        for directory in dest.parents:
            if directory == folder:
                break
            directory.chmod(0o755)
        dest.write_bytes(git("cat-file", "blob", oid))
        dest.chmod(0o644)


def build(sha, folder):
    stage(sha, folder)
    candidate = IMAGE + ":candidate"
    run(
        DOCKER,
        "build",
        "--target",
        # Legacy Docker builds every stage up to the target, including the heavy test stage.
        "base",
        "--tag",
        candidate,
        "--label",
        "org.opencontainers.image.revision=" + sha,
        str(folder),
        timeout=600,
        capture=False,
    )
    cid = run(DOCKER, "image", "inspect", "--format", "{{.Id}}", candidate).decode().strip()
    require(re.fullmatch("sha256:[0-9a-f]{64}", cid), "Ошибка сборки.")
    smoke = "studio-smoke-" + sha
    try:
        run(
            DOCKER,
            "run",
            "--name",
            smoke,
            "--rm",
            "--network",
            "none",
            "--user",
            "10001",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=512m",
            "--pids-limit=64",
            "--cpus=1",
            "--log-driver=none",
            "--tmpfs",
            "/tmp:size=32m,mode=1777",
            "--tmpfs",
            "/data:size=32m,uid=10001",
            "--tmpfs",
            "/app/.scratch:size=32m,uid=10001",
            "-e",
            "MODEL_PROVIDER=openai",
            "-e",
            "MODEL_BUDGET_USD=0",
            cid,
            "python",
            "-c",
            SMOKE,
            capture=False,
        )
    except Exception:
        run(DOCKER, "rm", "-f", smoke, capture=False)
        raise
    return cid


def compose(*args):
    return run(
        DOCKER, "compose", "--env-file", str(SETTINGS), "-f", str(COMPOSE), *args, timeout=150
    )


def current():
    cid = compose("ps", "-q", "renovation").decode().strip()
    require(re.fullmatch("[0-9a-f]{64}", cid), "Нет работающего сервиса renovation.")
    image, health = (
        run(DOCKER, "inspect", "--format", "{{.Image}} {{.State.Health.Status}}", cid)
        .decode()
        .split()
    )
    require(
        re.fullmatch("sha256:[0-9a-f]{64}", image) and health == "healthy",
        "Текущий сервис не прошёл healthcheck.",
    )
    return image


def activate(image):
    run(DOCKER, "tag", image, LATEST)
    compose(
        "up",
        "-d",
        "--no-build",
        "--no-deps",
        "--pull",
        "never",
        "--force-recreate",
        "--wait",
        "--wait-timeout",
        "95",
        "renovation",
    )
    require(current() == image, "Сервис запустился с неожиданным образом.")


def switch(candidate):
    old = current()
    if old == candidate:
        return
    run(DOCKER, "tag", old, IMAGE + ":previous")
    try:
        activate(candidate)
    except Exception:
        try:
            activate(old)
        except Exception:
            raise Stop(
                "Откат не прошёл. Вызовите администратора, сохранён образ :previous."
            ) from None
        raise Stop("Новая версия не прошла проверку. Предыдущий образ восстановлен.") from None


def deploy():
    trusted(REPO / ".git", directory=True)
    for path in [
        COMPOSE,
        SETTINGS,
        TRUST / "Dockerfile",
        TRUST / WORKFLOW,
        *(TRUST / name for name in REQUIREMENTS),
    ]:
        trusted(path)
    sha = fetch()
    check_ci(sha)
    with tempfile.TemporaryDirectory(dir=BASE, prefix=".candidate-") as folder:
        candidate = build(sha, Path(folder))
    require(fetch() == sha, "В main уже есть новые изменения. Повторите после CI.")
    check_ci(sha)
    switch(candidate)
    print("Studio готова. SHA", sha)


def main():
    require(len(sys.argv) == 1 and os.geteuid() == 0, "Нужен sudo без аргументов.")
    os.chdir("/")
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(ENV)
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGQUIT):
        signal.signal(sig, signal.SIG_IGN)
    trusted(BASE, directory=True)
    fd = os.open(BASE / ".team.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w"):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("Уже выполняется выкладка.") from None
        deploy()


if __name__ == "__main__":
    try:
        main()
    except Stop as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit(
            "Выкладка не завершена. Проверьте GitHub, сборку, smoke и состояние сервиса с администратором."
        )
