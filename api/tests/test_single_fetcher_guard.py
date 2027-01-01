"""Guard test: only shared/shorttrace_fetch/fetcher.py may open outbound page connections."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SHARED_FETCHER = REPO_ROOT / "shared" / "shorttrace_fetch" / "fetcher.py"

# Non-page internal infrastructure clients (operator webhooks, edge cache purge, internal health).
# No other module in api/app or worker/worker may import or call outbound HTTP/socket clients.
INTERNAL_NON_PAGE_ALLOWLIST: frozenset[str] = frozenset(
    {
        "api/app/alerts.py",
        "api/app/hot_cache.py",
        "worker/worker/alerts.py",
        "worker/worker/hot_cache.py",
        "worker/worker/monitor.py",
    }
)

FORBIDDEN_IMPORT_MODULES: frozenset[str] = frozenset(
    {
        "httpx",
        "http.client",
        "urllib.request",
        "requests",
        "urllib3",
        "aiohttp",
    }
)

FORBIDDEN_SOCKET_ATTRS: frozenset[str] = frozenset({"create_connection", "socket"})


def _find_outbound_violations(py_file: Path) -> list[str]:
    source = py_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(py_file))
    violations: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                if mod in FORBIDDEN_IMPORT_MODULES or any(
                    mod.startswith(f"{m}.") for m in FORBIDDEN_IMPORT_MODULES
                ):
                    violations.append(f"line {node.lineno}: import {mod}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod in FORBIDDEN_IMPORT_MODULES or any(
                mod.startswith(f"{m}.") for m in FORBIDDEN_IMPORT_MODULES
            ):
                violations.append(f"line {node.lineno}: from {mod} import ...")
            if mod == "urllib" and any(a.name == "request" for a in node.names):
                violations.append(f"line {node.lineno}: from urllib import request")
            if mod == "socket" and any(a.name in FORBIDDEN_SOCKET_ATTRS for a in node.names):
                violations.append(f"line {node.lineno}: from socket import ...")
        elif isinstance(node, ast.Attribute):
            if (
                isinstance(node.value, ast.Name)
                and node.value.id == "socket"
                and node.attr in FORBIDDEN_SOCKET_ATTRS
            ):
                violations.append(f"line {node.lineno}: socket.{node.attr}")
            if (
                isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "urllib"
                and node.value.attr == "request"
            ):
                violations.append(f"line {node.lineno}: urllib.request.{node.attr}")

    return violations


def test_only_shared_fetcher_makes_outbound_page_connections() -> None:
    assert SHARED_FETCHER.is_file(), (
        f"Shared hardened fetcher missing at {SHARED_FETCHER}. "
        "API and worker must share one hardened fetcher package."
    )

    offenders: dict[str, list[str]] = {}
    for root in (REPO_ROOT / "api" / "app", REPO_ROOT / "worker" / "worker"):
        for py_file in sorted(root.rglob("*.py")):
            rel = py_file.relative_to(REPO_ROOT).as_posix()
            if rel in INTERNAL_NON_PAGE_ALLOWLIST:
                continue
            found = _find_outbound_violations(py_file)
            if found:
                offenders[rel] = found

    assert not offenders, (
        "Modules outside shared/shorttrace_fetch/fetcher.py must not open outbound "
        f"page connections: {offenders}"
    )


def test_check_url_has_no_duplicate_fetcher_and_uses_shared_package() -> None:
    check_url_source = (REPO_ROOT / "api" / "app" / "check_url.py").read_text(encoding="utf-8")
    assert "def hardened_fetch_text" not in check_url_source
    assert "shorttrace_fetch" in check_url_source
