#!/usr/bin/env python3
"""Private, single-host Studio deployment. No credentials in arguments or stdout."""

import argparse
import getpass
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import warnings

HERE = Path(__file__).resolve().parent
ETC = Path("/etc/renovation-studio")
COMPOSE_FILE = HERE / "compose.yaml"


def check_host(host):
    hostname = host.lower()
    labels = hostname.split(".")
    if (
        len(hostname) > 253
        or len(labels) < 2
        or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", item) for item in labels)
        or not labels[-1].isalpha()
    ):
        raise SystemExit("Specify an ASCII DNS hostname only.")
    return hostname


def run(cmd, **kwargs):
    # Do not log stdout/stderr from child commands which handle server credentials.
    result = subprocess.run(
        cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=HERE, **kwargs
    )
    if result.returncode:
        raise SystemExit(
            "Command failed. Inspect the service locally. Do not share credentials or full logs."
        )
    return result.stdout


def compose(*args, **kwargs):
    return run(
        [
            "docker",
            "compose",
            "--env-file",
            str(ETC / "compose.env"),
            "-f",
            str(COMPOSE_FILE),
            *args,
        ],
        **kwargs,
    )


def check_private(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != 0o600
        or not info.st_size
    ):
        raise SystemExit(f"Expected a root-owned, nonempty 0600 file at {path}")


def write(name, data, *, public=False):
    # Replace each file atomically. Never overwrite an existing deployment on init.
    fd, tmp = tempfile.mkstemp(dir=ETC)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(data)
            if public:
                os.fchmod(fd, 0o644)
        os.replace(tmp, ETC / name)
    finally:
        Path(tmp).unlink(missing_ok=True)


def caddy_image():
    return re.search(r"^\s*image: (caddy:\S+)", COMPOSE_FILE.read_text(), re.M).group(1)


def initialize(host):
    check_host(host)
    if any(
        (ETC / name).exists()
        for name in (
            "compose.env",
            "mcp.env",
            "chat.env",
            "teacher.env",
            "teacher.password",
            "mongo.env",
        )
    ):
        raise SystemExit(
            "Deployment already initialized or incomplete. Keep its credentials and check the README."
        )
    # Caddy reads the password on stdin and returns a bcrypt hash.
    caddy = caddy_image()
    password = secrets.token_urlsafe(24)
    hashed = run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            caddy,
            "caddy",
            "hash-password",
            "--algorithm",
            "bcrypt",
        ],
        input=(password + "\n").encode(),
    ).strip()
    if not re.fullmatch(rb"\$2[aby]\$\d\d\$[./a-zA-Z0-9]{53}", hashed):
        raise SystemExit("Failed to hash password.")
    mongo_password = secrets.token_hex(32)
    write(
        "mongo.env",
        "MONGO_INITDB_ROOT_USERNAME=studio_admin\n"
        f"MONGO_INITDB_ROOT_PASSWORD={secrets.token_hex(32)}\n"
        f"CHAT_DB_PASSWORD={mongo_password}\n",
    )
    write(
        "chat.env",
        f"MONGO_URI=mongodb://chat:{mongo_password}@mongodb:27017/LibreChat?authSource=LibreChat\n"
        f"CREDS_KEY={secrets.token_hex(32)}\nCREDS_IV={secrets.token_hex(16)}\n"
        f"JWT_SECRET={secrets.token_hex(48)}\nJWT_REFRESH_SECRET={secrets.token_hex(48)}\n",
    )
    write("mcp.env", f"RENOVATION_MCP_SECRET={secrets.token_hex(32)}\n")
    write("teacher.env", "TEACHER_HASH='" + hashed.decode("ascii") + "'\n")
    write("teacher.password", password + "\n")
    write("compose.env", f"STUDIO_HOST={host}\nMODEL_BUDGET_USD=30\n")
    print("Local settings created. Teacher password file:", ETC / "teacher.password")


def render():
    for name in [
        "OPENAI_API_KEY.env",
        "GEMINI_API_KEY.env",
        "compose.env",
        "mcp.env",
        "teacher.env",
        "chat.env",
        "mongo.env",
    ]:
        check_private(ETC / name)
    # Only non-secret compose settings are read here. External keys are loaded by Docker.
    settings = dict(
        line.split("=", 1)
        for line in (ETC / "compose.env").read_text().splitlines()
        if line and not line.startswith("#")
    )
    host = check_host(settings["STUDIO_HOST"])
    if any(
        name in os.environ
        for name in (
            "STUDIO_HOST",
            "COMPOSE_PROJECT_NAME",
            "COMPOSE_FILE",
            "LIBRECHAT_IMAGE",
            "OPENAI_MODEL_ID",
            "MODEL_BUDGET_USD",
        )
    ):
        raise SystemExit("Unset deployment variables in the shell. Use compose.env only.")
    config = (HERE / "librechat.yaml.in").read_text().replace("__STUDIO_HOST__", host)
    # A container running as node must be able to read this bind mount. No secrets here.
    write("librechat.yaml", config, public=True)


def add_user(email, name, username):
    if (
        not re.fullmatch(r"[^\s@]+@[^\s@]+", email)
        or not re.fullmatch("[a-zA-Z0-9_.-]{3,48}", username)
        or not name.strip()
        or any(v.startswith("-") for v in (email, name, username))
    ):
        raise SystemExit("Provide a valid email address, name and username.")
    if not sys.stdin.isatty():
        raise SystemExit("Use an interactive terminal for password entry.")
    warnings.simplefilter("error", getpass.GetPassWarning)
    password = getpass.getpass("New LibreChat password (hidden): ")
    if not 14 <= len(password) <= 64 or password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords must match and contain 14–64 characters.")
    # v0.8.9 prompts only for password when email verification is specified. No TTY echo or password argument.
    output = compose(
        "exec",
        "-T",
        "librechat",
        "node",
        "config/create-user.js",
        email,
        name,
        username,
        "--email-verified=true",
        input=(password + "\n").encode(),
    )
    if b"User created successfully!" not in output:
        raise SystemExit("Account creation not confirmed.")
    print("Account created. The first account is the administrator.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init").add_argument("--host", required=True, type=check_host)
    commands.add_parser("check")
    commands.add_parser("up")
    commands.add_parser("status")
    user = commands.add_parser("user")
    for key in ("email", "name", "username"):
        user.add_argument(key)
    args = parser.parse_args()
    if os.getuid() != 0:
        raise SystemExit("Run as root on the new VPS.")
    os.umask(0o077)
    ETC.mkdir(mode=0o700, exist_ok=True)
    info = ETC.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise SystemExit("Expected a root-owned directory with permissions 0700.")
    if args.action == "init":
        initialize(args.host)
    elif args.action == "status":
        print(compose("ps", "--format", "{{.Service}} {{.State}} {{.Health}}").decode().strip())
    elif args.action == "user":
        add_user(args.email, args.name, args.username)
    else:
        render()
        compose("config", "--quiet")
        run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--env-file",
                str(ETC / "compose.env"),
                "-e",
                "TEACHER_HASH=" + "$2a$12$" + "x" * 53,
                "-v",
                str(HERE / "Caddyfile") + ":/etc/caddy/Caddyfile:ro",
                caddy_image(),
                "caddy",
                "validate",
                "--config",
                "/etc/caddy/Caddyfile",
                "--adapter",
                "caddyfile",
            ]
        )
        print("Compose and Caddy configuration validated.")
        if args.action == "up":
            compose("up", "-d", "--build", "--force-recreate", "--wait", "--wait-timeout", "210")
            print(
                "Containers started. Check the public HTTPS endpoints and a fresh signed-in conversation."
            )


if __name__ == "__main__":
    main()
