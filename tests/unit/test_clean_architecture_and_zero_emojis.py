"""Automated Clean Architecture dependency boundary & zero-emoji policy gate."""

from __future__ import annotations

import ast
from pathlib import Path
import re

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Comprehensive Unicode emoji & pictograph matcher (Emoticons, Dingbats, Misc Symbols,
# Supplemental Pictographs, Transport/Map, Regional Indicators, VS-16, ZWJ).
EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002600-\U000026FF"
    "\U00002700-\U000027BF"
    "\U0000FE0F"
    "\U0000200D"
    "]"
)

SCAN_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".css", ".html", ".md", ".yml", ".yaml"}
SKIP_DIRS = {"node_modules", "dist", ".git", "__pycache__", ".pytest_cache", ".venv", "venv"}


def _collect_imports(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.append(node.module)
    return found


def test_clean_architecture_and_zero_emojis_policy() -> None:
    """Enforce zero emojis across the entire repo AND Clean Architecture import boundaries."""
    # 1. Zero-emoji policy scan across every source, test, UI, script, Docker, and doc file
    emoji_violations: list[str] = []
    for path in PROJECT_ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() not in SCAN_EXTENSIONS and path.name not in ("Dockerfile", ".env.example"):
            continue
        # Exclude this regex literal definition file from self-matching its escape ranges
        if path.resolve() == Path(__file__).resolve():
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        match = EMOJI_PATTERN.search(content)
        if match:
            rel = path.relative_to(PROJECT_ROOT)
            emoji_violations.append(f"{rel}: found disallowed character U+{ord(match.group(0)):04X}")

    assert not emoji_violations, f"Zero-emoji policy violated: {emoji_violations}"

    # 2. Domain purity check: src/domain/ must have ZERO I/O, framework, or outer-layer imports
    forbidden_domain_prefixes = (
        "src.infrastructure",
        "src.use_cases",
        "src.config",
        "dashboard",
        "httpx",
        "sqlite3",
        "aiosqlite",
        "fastapi",
        "pydantic",
        "uvicorn",
        "requests",
    )
    for py_file in (PROJECT_ROOT / "src" / "domain").rglob("*.py"):
        for mod in _collect_imports(py_file):
            for bad in forbidden_domain_prefixes:
                assert not (mod == bad or mod.startswith(f"{bad}.")), (
                    f"Clean Architecture violation in {py_file.name}: forbidden import '{mod}'"
                )

    # 3. Use-cases isolation check: src/use_cases/ must NEVER import src.infrastructure or dashboard
    for py_file in (PROJECT_ROOT / "src" / "use_cases").rglob("*.py"):
        for mod in _collect_imports(py_file):
            assert not (
                mod == "src.infrastructure"
                or mod.startswith("src.infrastructure.")
                or mod == "dashboard"
                or mod.startswith("dashboard.")
            ), f"Clean Architecture violation in {py_file.name}: forbidden outer-layer import '{mod}'"

    # 4. Dashboard API read-only SQLite policy check
    api_source = (PROJECT_ROOT / "dashboard" / "api" / "app.py").read_text(encoding="utf-8")
    assert "?mode=ro" in api_source, "Dashboard API must open SQLite strictly with ?mode=ro"
    assert "uri=True" in api_source, "Dashboard API must pass uri=True to sqlite3.connect"
    for write_kw in ("INSERT INTO", "UPDATE ", "DELETE FROM", "CREATE TABLE", "DROP TABLE"):
        assert write_kw not in api_source.upper(), f"Dashboard API must be read-only; found '{write_kw}'"
