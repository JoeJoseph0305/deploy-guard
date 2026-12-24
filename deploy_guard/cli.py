"""Command-line interface for deploy-guard."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .core import find_compose_file, format_markdown, run_checks


def _port_type(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port out of range: {port}")
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deploy-guard",
        description="部署前安全检查：输出 PASS / WARN / BLOCK，"
                    "让 AI agent 或人在部署前先过一道安全门。",
    )
    parser.add_argument("--version", action="version",
                        version=f"deploy-guard {__version__}")
    parser.add_argument("--project", default=".",
                        help="项目目录（默认：当前目录）")
    parser.add_argument("--env-file", default=None,
                        help="env 文件路径，相对路径按项目目录解析（默认：<project>/.env）")
    parser.add_argument("--require-env", action="append", default=[],
                        metavar="KEY",
                        help="必填的环境变量名，可重复传入")
    parser.add_argument("--compose-file", default=None,
                        help="compose 文件路径，相对路径按项目目录解析"
                             "（默认：自动探测 docker-compose.yml/yaml、compose.yml/yaml）")
    parser.add_argument("--port", action="append", default=[], type=_port_type,
                        metavar="N", help="要求空闲的端口，可重复传入")
    parser.add_argument("--min-disk-gb", type=float, default=2.0,
                        help="最低可用磁盘空间 GiB（默认：2）")
    parser.add_argument("--allow-dirty", action="store_true",
                        help="git 工作区不干净时降级为 WARN（默认 BLOCK）")
    parser.add_argument("--format", choices=("markdown", "json"),
                        default="markdown", help="报告格式（默认：markdown）")
    parser.add_argument("--output", default=None, metavar="FILE",
                        help="将报告写入文件（同时仍打印到 stdout）")
    return parser


def _resolve(project: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else project / path


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    project = Path(args.project).expanduser()
    if not project.is_dir():
        print(f"deploy-guard: project directory not found: {project}",
              file=sys.stderr)
        return 2
    project = project.resolve()

    env_path = _resolve(project, args.env_file) if args.env_file else project / ".env"

    compose_explicit = args.compose_file is not None
    if compose_explicit:
        compose_path: Path | None = _resolve(project, args.compose_file)
    else:
        compose_path = find_compose_file(project)

    report = run_checks(
        project=project,
        env_path=env_path,
        required_env=list(args.require_env),
        compose_path=compose_path,
        compose_explicit=compose_explicit,
        ports=list(args.port),
        min_disk_gb=args.min_disk_gb,
        allow_dirty=args.allow_dirty,
    )

    if args.format == "json":
        text = json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
    else:
        text = format_markdown(report)

    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
