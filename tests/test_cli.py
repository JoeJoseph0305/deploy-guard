import io
import json
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from deploy_guard.cli import main

GOOD_COMPOSE = """\
services:
  web:
    image: nginx:1.27-alpine
"""


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def make_project(tmp: str, env_text: str, compose_text: str = GOOD_COMPOSE) -> Path:
    project = Path(tmp)
    (project / ".env").write_text(env_text)
    (project / "docker-compose.yml").write_text(compose_text)
    return project


class TestCliEndToEnd(unittest.TestCase):
    def test_pass_project_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, "DATABASE_URL=postgres://db/app\n")
            code, out, _ = run_cli([
                "--project", str(project),
                "--require-env", "DATABASE_URL",
                "--min-disk-gb", "0",
            ])
            self.assertEqual(code, 0)
            self.assertIn("**PASS**", out)
            self.assertIn("回滚清单", out)

    def test_block_project_exit_2_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(
                tmp,
                "SECRET=changeme\n",
                "services:\n  app:\n    image: app:latest\n    privileged: true\n",
            )
            code, out, _ = run_cli([
                "--project", str(project),
                "--require-env", "SECRET",
                "--require-env", "DATABASE_URL",
                "--min-disk-gb", "0",
                "--format", "json",
            ])
            self.assertEqual(code, 2)
            report = json.loads(out)
            self.assertEqual(report["verdict"], "BLOCK")
            self.assertEqual(report["exit_code"], 2)
            self.assertTrue(report["rollback_checklist"])
            by_name = {c["name"]: c["status"] for c in report["checks"]}
            self.assertEqual(by_name["env:SECRET"], "BLOCK")
            self.assertEqual(by_name["env:DATABASE_URL"], "BLOCK")
            self.assertEqual(by_name["compose:privileged"], "BLOCK")
            self.assertEqual(by_name["compose:latest"], "WARN")

    def test_missing_compose_auto_warn_explicit_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".env").write_text("A=1\n")
            code, out, _ = run_cli(
                ["--project", str(project), "--min-disk-gb", "0",
                 "--format", "json"])
            self.assertEqual(code, 1)  # WARN
            self.assertEqual(json.loads(out)["verdict"], "WARN")

            code, out, _ = run_cli(
                ["--project", str(project), "--min-disk-gb", "0",
                 "--compose-file", "nope.yml", "--format", "json"])
            self.assertEqual(code, 2)  # BLOCK
            self.assertEqual(json.loads(out)["verdict"], "BLOCK")

    def test_occupied_port_blocks_free_port_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, "A=1\n")
            with socket.socket() as held:
                held.bind(("0.0.0.0", 0))
                held.listen(1)
                busy_port = held.getsockname()[1]
                code, out, _ = run_cli([
                    "--project", str(project), "--min-disk-gb", "0",
                    "--port", str(busy_port), "--format", "json",
                ])
                self.assertEqual(code, 2)
                by_name = {c["name"]: c["status"]
                           for c in json.loads(out)["checks"]}
                self.assertEqual(by_name[f"port:{busy_port}"], "BLOCK")

    def test_output_file_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp, "A=1\n")
            output = Path(tmp) / "report.md"
            code, _, _ = run_cli([
                "--project", str(project), "--min-disk-gb", "0",
                "--output", str(output),
            ])
            self.assertEqual(code, 0)
            self.assertIn("deploy-guard", output.read_text())

    def test_missing_project_dir(self):
        code, _, err = run_cli(["--project", "/nonexistent/deploy-guard-test"])
        self.assertEqual(code, 2)
        self.assertIn("not found", err)


if __name__ == "__main__":
    unittest.main()
