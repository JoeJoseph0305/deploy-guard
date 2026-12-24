"""Core checks for deploy-guard.

Zero runtime dependencies. Compose checks are intentionally line-based
heuristics (no YAML parser): they catch common risky patterns but do not
validate full Compose semantics.
"""

from __future__ import annotations

import re
import shutil
import socket
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

PASS = "PASS"
WARN = "WARN"
BLOCK = "BLOCK"
SKIP = "SKIP"

COMPOSE_CANDIDATES = (
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
)

_PLACEHOLDER_PATTERNS = (
    # Also catch placeholders embedded in URLs, e.g. postgres://u:changeme@db
    re.compile(r"(?<![A-Za-z0-9])change[_-]?me(?![A-Za-z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Za-z0-9])your[_-]", re.IGNORECASE),
    re.compile(r"(?<![A-Za-z0-9])x{3,}(?![A-Za-z0-9])", re.IGNORECASE),
    re.compile(r"<[^>]+>"),
    re.compile(r"^(todo|replace[_-]?me|placeholder)$", re.IGNORECASE),
)


@dataclass
class CheckResult:
    name: str
    status: str  # PASS / WARN / BLOCK / SKIP
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Report:
    project: str
    verdict: str
    exit_code: int
    checks: list[CheckResult] = field(default_factory=list)
    rollback_checklist: list[str] = field(default_factory=list)
    generated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "project": self.project,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "generated_at": self.generated_at,
            "checks": [c.to_dict() for c in self.checks],
            "rollback_checklist": list(self.rollback_checklist),
        }


# --------------------------------------------------------------------------
# Env parsing / checks (pure, testable)
# --------------------------------------------------------------------------

def parse_env_text(text: str) -> dict[str, str]:
    """Parse dotenv-style text into a dict. Later keys win."""
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        # Strip inline comment only for unquoted values.
        if value and value[0] not in ("'", '"'):
            hash_pos = value.find(" #")
            if hash_pos != -1:
                value = value[:hash_pos].rstrip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key] = value
    return result


def is_placeholder(value: str) -> bool:
    v = value.strip()
    return any(p.search(v) for p in _PLACEHOLDER_PATTERNS)


def check_env(
    env_path: Path | None,
    required_keys: list[str] | tuple[str, ...] = (),
) -> list[CheckResult]:
    """Check env file existence and required keys."""
    required = list(required_keys)
    if env_path is None or not env_path.is_file():
        shown = str(env_path) if env_path else ".env"
        if required:
            return [CheckResult(
                "env-file", BLOCK,
                f"Env file not found: {shown} "
                f"(required keys cannot be verified: {', '.join(required)})",
            )]
        return [CheckResult(
            "env-file", WARN,
            f"Env file not found: {shown} (no required keys specified)",
        )]

    results = [CheckResult("env-file", PASS, f"Env file exists: {env_path}")]
    values = parse_env_text(env_path.read_text(encoding="utf-8", errors="replace"))

    for key in required:
        if key not in values:
            results.append(CheckResult(
                f"env:{key}", BLOCK, f"Required env key missing: {key}"))
        elif not values[key].strip():
            results.append(CheckResult(
                f"env:{key}", BLOCK, f"Required env key is empty: {key}"))
        elif is_placeholder(values[key]):
            results.append(CheckResult(
                f"env:{key}", BLOCK,
                f"Required env key still has a placeholder value: {key}"))
        else:
            results.append(CheckResult(
                f"env:{key}", PASS, f"Required env key present: {key}"))
    return results


# --------------------------------------------------------------------------
# Compose checks (pure, line-based heuristic)
# --------------------------------------------------------------------------

def check_compose_text(text: str) -> list[CheckResult]:
    """Heuristic line-based checks on Compose file content."""
    results: list[CheckResult] = []
    lines = text.splitlines()

    if re.search(r"^services\s*:", text, re.MULTILINE):
        results.append(CheckResult(
            "compose:services", PASS, "Compose file defines services:"))
    else:
        results.append(CheckResult(
            "compose:services", BLOCK,
            "Compose file has no top-level services: section"))

    latest_images: list[str] = []
    privileged = False
    host_network = False
    for raw in lines:
        line = raw.strip()
        if line.startswith("#"):
            continue
        m = re.match(r"image\s*:\s*['\"]?([^'\"\s#]+)", line)
        if m:
            image = m.group(1)
            # No tag (and no digest) implies :latest in Docker.
            name_part = image.split("@")[0]
            last_segment = name_part.rsplit("/", 1)[-1]
            if image.endswith(":latest") or ":" not in last_segment:
                latest_images.append(image)
        if re.match(r"privileged\s*:\s*true\b", line, re.IGNORECASE):
            privileged = True
        if re.match(r"network_mode\s*:\s*['\"]?host['\"]?\s*$", line, re.IGNORECASE):
            host_network = True

    if latest_images:
        results.append(CheckResult(
            "compose:latest", WARN,
            "Unpinned / :latest image(s): " + ", ".join(sorted(set(latest_images)))
            + " — pin an explicit version for reproducible deploys"))
    else:
        results.append(CheckResult(
            "compose:latest", PASS, "All images use pinned tags"))

    if privileged:
        results.append(CheckResult(
            "compose:privileged", BLOCK,
            "privileged: true found — container gets full host access; "
            "requires explicit human approval"))
    else:
        results.append(CheckResult(
            "compose:privileged", PASS, "No privileged containers"))

    if host_network:
        results.append(CheckResult(
            "compose:host-network", WARN,
            "network_mode: host found — container shares the host network namespace"))
    else:
        results.append(CheckResult(
            "compose:host-network", PASS, "No host network mode"))

    return results


# --------------------------------------------------------------------------
# System / git checks
# --------------------------------------------------------------------------

def _run_git(project: Path, args: list[str]) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["git", "-C", str(project), *args],
            capture_output=True, text=True, timeout=15,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def check_git(project: Path, allow_dirty: bool = False) -> list[CheckResult]:
    proc = _run_git(project, ["status", "--porcelain"])
    if proc is None:
        return [CheckResult("git", SKIP, "git executable not available; check skipped")]
    if proc.returncode != 0:
        return [CheckResult(
            "git", SKIP,
            "Not a git repository (or git status failed); working-tree check skipped")]
    dirty = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not dirty:
        return [CheckResult("git", PASS, "Git working tree is clean")]
    preview = "; ".join(dirty[:5])
    if len(dirty) > 5:
        preview += f"; … (+{len(dirty) - 5} more)"
    status = WARN if allow_dirty else BLOCK
    note = "allowed by --allow-dirty" if allow_dirty else "commit or stash before deploying"
    return [CheckResult(
        "git", status,
        f"Git working tree has {len(dirty)} uncommitted change(s): {preview} ({note})")]


def check_env_tracked_by_git(project: Path, env_path: Path | None) -> list[CheckResult]:
    """Warn if the env file is tracked by git (secret leak risk)."""
    if env_path is None or not env_path.is_file():
        return []
    try:
        rel = env_path.resolve().relative_to(project.resolve())
    except ValueError:
        return []
    proc = _run_git(project, ["ls-files", "--error-unmatch", "--", str(rel)])
    if proc is not None and proc.returncode == 0:
        return [CheckResult(
            "env-tracked", WARN,
            f"Env file is tracked by git: {rel} — secrets may leak; "
            "remove it from the repo and rotate exposed values")]
    return []


def check_disk(project: Path, min_disk_gb: float) -> list[CheckResult]:
    try:
        free_gb = shutil.disk_usage(project).free / (1024 ** 3)
    except OSError as exc:
        return [CheckResult("disk", WARN, f"Could not check disk space: {exc}")]
    if free_gb >= min_disk_gb:
        return [CheckResult(
            "disk", PASS,
            f"Free disk space {free_gb:.1f} GiB >= required {min_disk_gb:g} GiB")]
    return [CheckResult(
        "disk", BLOCK,
        f"Free disk space {free_gb:.1f} GiB < required {min_disk_gb:g} GiB")]


def check_port(port: int) -> CheckResult:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("0.0.0.0", port))
    except OSError as exc:
        return CheckResult(
            f"port:{port}", BLOCK,
            f"Port {port} is not free to bind ({exc.strerror or exc})")
    finally:
        sock.close()
    return CheckResult(f"port:{port}", PASS, f"Port {port} is free")


def find_compose_file(project: Path) -> Path | None:
    for name in COMPOSE_CANDIDATES:
        candidate = project / name
        if candidate.is_file():
            return candidate
    return None


# --------------------------------------------------------------------------
# Verdict / report
# --------------------------------------------------------------------------

def aggregate_verdict(checks: list[CheckResult]) -> tuple[str, int]:
    """Return (verdict, exit_code): BLOCK=2, WARN=1, PASS=0."""
    statuses = {c.status for c in checks}
    if BLOCK in statuses:
        return BLOCK, 2
    if WARN in statuses:
        return WARN, 1
    return PASS, 0


def build_rollback_checklist(verdict: str) -> list[str]:
    items = [
        "记录当前线上版本：git commit、镜像 tag / digest、部署时间",
        "备份数据库与关键配置（.env、compose 文件），确认备份可恢复",
        "确认回滚命令可执行（如 docker compose up -d <旧镜像> 或 git checkout <旧 commit> 后重新部署）",
        "部署后检查健康端点与核心日志，观察至少一个业务高峰或 15 分钟",
        "若健康检查失败：立即回滚到上一版本，再排查，不要在生产上边改边试",
        "通知相关方部署结果（版本、时间、回滚是否触发）",
    ]
    if verdict == BLOCK:
        items.insert(0, "本次检查为 BLOCK：先修复所有 BLOCK 项并重新运行 deploy-guard，禁止直接部署")
    elif verdict == WARN:
        items.insert(0, "本次检查为 WARN：逐项确认风险可接受，并由人工明确批准后再部署")
    return items


def run_checks(
    project: Path,
    env_path: Path | None,
    required_env: list[str],
    compose_path: Path | None,
    compose_explicit: bool,
    ports: list[int],
    min_disk_gb: float,
    allow_dirty: bool,
) -> Report:
    checks: list[CheckResult] = []
    checks.extend(check_git(project, allow_dirty=allow_dirty))
    checks.extend(check_env(env_path, required_env))
    checks.extend(check_env_tracked_by_git(project, env_path))

    if compose_path is None:
        if compose_explicit:
            checks.append(CheckResult(
                "compose-file", BLOCK, "Specified compose file not found"))
        else:
            checks.append(CheckResult(
                "compose-file", WARN,
                "No compose file found (looked for "
                + ", ".join(COMPOSE_CANDIDATES) + ")"))
    elif not compose_path.is_file():
        checks.append(CheckResult(
            "compose-file", BLOCK,
            f"Specified compose file not found: {compose_path}"))
    else:
        checks.append(CheckResult(
            "compose-file", PASS, f"Compose file exists: {compose_path}"))
        checks.extend(check_compose_text(
            compose_path.read_text(encoding="utf-8", errors="replace")))

    checks.extend(check_disk(project, min_disk_gb))
    for port in ports:
        checks.append(check_port(port))

    verdict, exit_code = aggregate_verdict(checks)
    return Report(
        project=str(project),
        verdict=verdict,
        exit_code=exit_code,
        checks=checks,
        rollback_checklist=build_rollback_checklist(verdict),
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


_STATUS_ICON = {PASS: "✅", WARN: "⚠️", BLOCK: "⛔", SKIP: "⏭️"}


def format_markdown(report: Report) -> str:
    icon = _STATUS_ICON.get(report.verdict, "")
    lines = [
        "# deploy-guard 部署前检查报告",
        "",
        f"- 项目目录：`{report.project}`",
        f"- 生成时间（UTC）：{report.generated_at}",
        f"- 结论：{icon} **{report.verdict}**（exit code {report.exit_code}）",
        "",
        "## 检查结果",
        "",
        "| 状态 | 检查项 | 说明 |",
        "| --- | --- | --- |",
    ]
    for c in report.checks:
        message = c.message.replace("|", "\\|")
        lines.append(
            f"| {_STATUS_ICON.get(c.status, '')} {c.status} | `{c.name}` | {message} |")
    lines += ["", "## 回滚清单", ""]
    lines += [f"- [ ] {item}" for item in report.rollback_checklist]
    lines.append("")
    return "\n".join(lines)
