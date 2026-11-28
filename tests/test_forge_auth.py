from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
from threading import Thread
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from erepo_patch import cli, forge
from erepo_patch.errors import PatchError


@contextmanager
def server(callback):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            callback(self)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}"
        finally:
            httpd.shutdown()
            thread.join()


class ForgeAuthTests(unittest.TestCase):
    def test_keys_sent_only_to_expected_api_and_anonymous_works(self):
        cases = (
            ("github.com", "GITHUB_API_KEY", "authorization", "Bearer "),
            ("gitlab.com", "GITLAB_API_KEY", "private-token", ""),
            ("codeberg.org", "codeberg_api_key", "authorization", "token "),
        )
        env = {key: "test_" + key for _, key, _, _ in cases}
        requests = []

        def accept(handler):
            requests.append({k.lower(): v for k, v in handler.headers.items()})
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b'{"available": true}')

        for host, key, header, prefix in cases:
            with (
                self.subTest(host=host),
                server(accept) as origin,
                patch.dict(forge.API_ORIGINS, {host: origin}),
            ):
                with patch.dict(os.environ, env, clear=True):
                    self.assertTrue(forge.api_object(host, "/fixture")["available"])
                self.assertEqual(requests[-1][header], prefix + env[key])
                self.assertFalse(
                    any(
                        secret in str(requests[-1])
                        for other, secret in env.items()
                        if other != key
                    )
                )
                with patch.dict(os.environ, {}, clear=True):
                    self.assertTrue(forge.api_object(host, "/fixture")["available"])
                self.assertNotIn("authorization", requests[-1])
                self.assertNotIn("private-token", requests[-1])

    def test_cross_origin_redirect_is_not_followed(self):
        redirected = []

        def redirect(handler):
            handler.send_response(302)
            handler.send_header("Location", destination + "/redirected")
            handler.end_headers()

        with (
            server(lambda handler: redirected.append(handler.path)) as destination,
            server(redirect) as origin,
            patch.dict(
                os.environ,
                {"GITHUB_API_KEY": "redirect-secret"},
                clear=True,
            ),
            patch.dict(forge.API_ORIGINS, {"github.com": origin}),
        ):
            with self.assertRaises(PatchError) as error:
                forge.api_read("github.com", "/fixture")
        self.assertEqual(error.exception.code, "forge_http")
        self.assertIn("302", str(error.exception))
        self.assertNotIn("redirect-secret", str(error.exception))
        self.assertEqual(redirected, [])

    def test_registry_and_json_never_store_api_key(self):
        secret = "example-key-must-not-appear"
        calls = []

        def api(handler):
            calls.append(handler.path)
            if len(calls) > 1:
                handler.send_response(429)
                handler.end_headers()
                handler.wfile.write(secret.encode())
                return
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(
                json.dumps(
                    {
                        "state": "open",
                        "merged": False,
                        "base": {"sha": "a" * 40},
                        "head": {"sha": "b" * 40},
                    }
                ).encode()
            )

        with (
            tempfile.TemporaryDirectory(dir="/var/tmp") as scratch,
            server(api) as origin,
            patch.dict(
                forge.API_ORIGINS,
                {"github.com": origin},
            ),
            patch.dict(
                os.environ,
                {"GITHUB_API_KEY": secret, "EREPO_PATCH_STATE_DIR": scratch},
                clear=True,
            ),
            patch.object(
                cli,
                "repo_path",
                return_value=Path(scratch),
            ),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(
                    cli.main(
                        [
                            "--json",
                            "add",
                            "http://www.github.com/gentoo-zh/overlay/pull/5",
                        ]
                    ),
                    0,
                )
            registry = Path(scratch) / "registry.json"
            self.assertNotIn(secret, output.getvalue())
            saved = registry.read_text()
            self.assertNotIn(secret, saved)
            failure = io.StringIO()
            with redirect_stdout(failure):
                self.assertNotEqual(cli.main(["--json", "apply"]), 0)
            report = json.loads(failure.getvalue())
            self.assertIn("rate limit", report["errors"][0]["message"])
            self.assertNotIn(secret, failure.getvalue())
            self.assertEqual(registry.read_text(), saved)

    def test_rate_limit_reports_forge_without_echoing_server_text(self):
        response = HTTPError(
            "https://api.github.com/fixture",
            403,
            "server-reflected-secret",
            {"X-RateLimit-Remaining": "0"},
            io.BytesIO(b"server-reflected-secret"),
        )
        with (
            patch.object(forge, "build_opener") as make,
            self.assertRaises(PatchError) as error,
        ):
            make.return_value.open.side_effect = response
            forge.api_read("github.com", "/fixture")
        self.assertEqual(error.exception.code, "forge_http")
        self.assertIn("github.com API: HTTP 403", str(error.exception))
        self.assertIn("rate limit", str(error.exception))
        self.assertNotIn("server-reflected-secret", str(error.exception))
