#!/usr/bin/env python3
"""Offline invariants. Does not read /etc, contact Docker or use keys."""

from pathlib import Path
import tempfile
from unittest.mock import patch
import unittest

import yaml
import manage


BASE = Path(__file__).parent
SERVICES = yaml.safe_load((BASE / "compose.yaml").read_text())["services"]
CHAT = yaml.safe_load((BASE / "librechat.yaml.in").read_text())
PROXY = (BASE / "Caddyfile").read_text()


class ConfigurationTest(unittest.TestCase):
    def test_isolation(self):
        published = {k for k, s in SERVICES.items() if s.get("ports")}
        self.assertEqual(published, {"caddy"})
        self.assertEqual(SERVICES["mongodb"]["networks"], ["database"])
        self.assertNotIn("database", SERVICES["renovation"]["networks"])
        for key in ("OPENAI_API_KEY", "GEMINI_API_KEY", "mcp"):
            services = {
                n
                for n, s in SERVICES.items()
                if "/etc/renovation-studio/" + key + ".env" in s.get("env_file", [])
            }
            expected = {"renovation"}
            if key != "GEMINI_API_KEY":
                expected.add("librechat")
            if key == "mcp":
                expected.add("caddy")
            self.assertEqual(services, expected)
        for service in SERVICES.values():
            if "image" in service:
                self.assertRegex(service["image"], r"@sha256:[0-9a-f]{64}\}?$")

    def test_librechat(self):
        self.assertEqual(SERVICES["librechat"]["environment"]["ALLOW_REGISTRATION"], "false")
        self.assertEqual(SERVICES["librechat"]["environment"]["ALLOW_SOCIAL_REGISTRATION"], "false")
        self.assertTrue(CHAT["mcpSettings"]["apps"])
        self.assertEqual(CHAT["mcpSettings"]["allowedAddresses"], ["renovation:8000"])
        self.assertEqual(CHAT["modelSpecs"]["list"][0]["mcpServers"], ["renovation"])
        mcp = CHAT["mcpServers"]["renovation"]
        self.assertNotIn("requestHeaders", mcp)
        self.assertEqual(
            mcp["headers"],
            {
                "X-User-ID": "{{LIBRECHAT_USER_ID}}",
                "X-Service-Key": "$" + "{RENOVATION_MCP_SECRET}",
            },
        )
        self.assertNotIn("LIBRECHAT_BODY", str(CHAT))

    def test_proxy(self):
        ip = SERVICES["caddy"]["networks"]["studio"]["ipv4_address"]
        self.assertEqual(SERVICES["renovation"]["command"][-1], ip)
        _, sandbox = PROXY.split("https://{$STUDIO_HOST}:8443 {")
        sandbox, studio = sandbox.split("https://{$STUDIO_HOST}:9443 {")
        self.assertIn("path /api/mcp/sandbox", sandbox)
        self.assertNotIn("basic_auth", sandbox)
        self.assertIn("header_up -Cookie", sandbox)
        self.assertIn("header_up Host {$STUDIO_HOST}:9443", studio)
        self.assertIn("@allowed path /studio /studio/* /health", studio)
        self.assertIn("basic_auth", studio)
        self.assertIn("X-Studio-User {http.auth.user.id}", studio)
        self.assertIn("X-Service-Key {env.RENOVATION_MCP_SECRET}", studio)
        self.assertIn("not header Origin https://{$STUDIO_HOST}:9443", studio)

    def test_config_render_does_not_read_keys(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(manage, "ETC", Path(temp)),
            patch.object(manage, "check_private"),
            patch.dict(manage.os.environ, clear=True),
        ):
            (Path(temp) / "compose.env").write_text("STUDIO_HOST=studio.example.org\n")
            manage.render()
            result = yaml.safe_load((Path(temp) / "librechat.yaml").read_text())
            self.assertEqual(
                result["mcpAppSandbox"]["url"], "https://studio.example.org:8443/api/mcp/sandbox"
            )
            self.assertEqual(
                result["mcpServers"]["renovation"]["headers"]["X-Service-Key"],
                "$" + "{RENOVATION_MCP_SECRET}",
            )

    def test_hostname(self):
        for value in ("host", "127.0.0.1", "host.example:8080", "a.co/..", "a.b\nOTHER=1", ".a.co"):
            with self.assertRaises(SystemExit):
                manage.check_host(value)

    def test_initialization_and_cli_do_not_publish_passwords(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(manage, "ETC", Path(temp)),
            patch.object(manage, "run", return_value=b"$2a$12$" + b"X" * 53) as run,
        ):
            manage.initialize("sample.example.org")
            path = Path(temp)
            self.assertEqual((path / "teacher.password").stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                run.call_args.kwargs["input"], (path / "teacher.password").read_bytes()
            )
            self.assertNotIn(
                (path / "teacher.password").read_text().strip(), str(run.call_args.args)
            )
            with self.assertRaises(SystemExit):
                manage.initialize("sample.example.org")
            with (
                patch.object(manage.sys.stdin, "isatty", return_value=True),
                patch.object(manage.getpass, "getpass", return_value="offline-credential"),
            ):
                run.return_value = b"User created successfully!"
                manage.add_user("a@example.org", "Test", "tester")
                self.assertNotIn("offline-credential", str(run.call_args.args))
                self.assertEqual(run.call_args.kwargs["input"], b"offline-credential\n")


if __name__ == "__main__":
    unittest.main()
