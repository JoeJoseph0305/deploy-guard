"""deploy-guard — pre-deploy safety gate for DevOps / AI-agent workflows."""

__version__ = "0.1.0"

from .core import (  # noqa: E402,F401
    CheckResult,
    Report,
    aggregate_verdict,
    check_compose_text,
    check_env,
    format_markdown,
    parse_env_text,
)

__all__ = [
    "__version__",
    "CheckResult",
    "Report",
    "aggregate_verdict",
    "check_compose_text",
    "check_env",
    "format_markdown",
    "parse_env_text",
]
