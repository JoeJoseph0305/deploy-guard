import tempfile
import unittest
from pathlib import Path

from deploy_guard.core import (
    BLOCK,
    PASS,
    WARN,
    CheckResult,
    aggregate_verdict,
    check_compose_text,
    check_env,
    is_placeholder,
    parse_env_text,
)


def statuses(results):
    return {r.name: r.status for r in results}


class TestParseEnvText(unittest.TestCase):
    def test_basic_and_comments(self):
        values = parse_env_text(
            "# comment\n\nDATABASE_URL=postgres://db/app\nDEBUG=false\n")
        self.assertEqual(values["DATABASE_URL"], "postgres://db/app")
        self.assertEqual(values["DEBUG"], "false")

    def test_export_quotes_and_inline_comment(self):
        values = parse_env_text(
            'export TOKEN="abc 123"\nNAME=\'my app\'\nPORT=8080 # web\n')
        self.assertEqual(values["TOKEN"], "abc 123")
        self.assertEqual(values["NAME"], "my app")
        self.assertEqual(values["PORT"], "8080")

    def test_malformed_lines_ignored_and_later_wins(self):
        values = parse_env_text("NO_EQUALS\nA=1\nA=2\n=orphan\n")
        self.assertEqual(values, {"A": "2"})

    def test_value_containing_equals(self):
        self.assertEqual(parse_env_text("K=a=b=c\n")["K"], "a=b=c")


class TestPlaceholder(unittest.TestCase):
    def test_placeholders(self):
        for value in ("changeme", "ChangeMe", "your_api_key", "your-token",
                      "xxx", "XXXX", "<your-secret>", "TODO", "replace_me",
                      "postgres://user:changeme@db:5432/app"):
            self.assertTrue(is_placeholder(value), value)

    def test_real_values(self):
        for value in ("s3cr3t-value", "postgres://db/app", "8080", "x"):
            self.assertFalse(is_placeholder(value), value)


class TestCheckEnv(unittest.TestCase):
    def test_missing_file_with_required_is_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = check_env(Path(tmp) / ".env", ["DATABASE_URL"])
            self.assertEqual(statuses(results)["env-file"], BLOCK)

    def test_missing_file_without_required_is_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = check_env(Path(tmp) / ".env", [])
            self.assertEqual(statuses(results)["env-file"], WARN)

    def test_missing_empty_and_placeholder_keys_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("EMPTY=\nSECRET=changeme\nGOOD=real-value\n")
            result = statuses(check_env(env, ["MISSING", "EMPTY", "SECRET", "GOOD"]))
            self.assertEqual(result["env-file"], PASS)
            self.assertEqual(result["env:MISSING"], BLOCK)
            self.assertEqual(result["env:EMPTY"], BLOCK)
            self.assertEqual(result["env:SECRET"], BLOCK)
            self.assertEqual(result["env:GOOD"], PASS)


GOOD_COMPOSE = """\
services:
  web:
    image: nginx:1.27-alpine
    ports:
      - "8080:80"
  db:
    image: postgres:16.4
"""

RISKY_COMPOSE = """\
services:
  app:
    image: myapp:latest
    privileged: true
    network_mode: host
  worker:
    image: redis
"""


class TestCheckComposeText(unittest.TestCase):
    def test_good_compose_all_pass(self):
        result = statuses(check_compose_text(GOOD_COMPOSE))
        self.assertEqual(set(result.values()), {PASS})

    def test_risky_compose(self):
        result = statuses(check_compose_text(RISKY_COMPOSE))
        self.assertEqual(result["compose:services"], PASS)
        self.assertEqual(result["compose:latest"], WARN)   # :latest + untagged
        self.assertEqual(result["compose:privileged"], BLOCK)
        self.assertEqual(result["compose:host-network"], WARN)

    def test_missing_services_is_block(self):
        result = statuses(check_compose_text("volumes:\n  data:\n"))
        self.assertEqual(result["compose:services"], BLOCK)

    def test_registry_port_not_mistaken_for_tag(self):
        text = "services:\n  app:\n    image: localhost:5000/myapp\n"
        self.assertEqual(statuses(check_compose_text(text))["compose:latest"], WARN)
        text = "services:\n  app:\n    image: localhost:5000/myapp:v1.2\n"
        self.assertEqual(statuses(check_compose_text(text))["compose:latest"], PASS)


class TestAggregateVerdict(unittest.TestCase):
    def test_pass_warn_block(self):
        self.assertEqual(aggregate_verdict([]), (PASS, 0))
        self.assertEqual(
            aggregate_verdict([CheckResult("a", PASS, "")]), (PASS, 0))
        self.assertEqual(
            aggregate_verdict([CheckResult("a", PASS, ""),
                               CheckResult("b", WARN, "")]), (WARN, 1))
        self.assertEqual(
            aggregate_verdict([CheckResult("a", WARN, ""),
                               CheckResult("b", BLOCK, "")]), (BLOCK, 2))


if __name__ == "__main__":
    unittest.main()
