"""Deterministic, non-executing source analysis for the OMNIS CodeEvolve bridge.

This module reports bounded static findings only. It never executes, rewrites,
imports, or persists submitted source code, and it deliberately emits no
synthetic quality/performance scores.
"""
from __future__ import annotations

import ast
import hashlib
import re
from pathlib import PurePosixPath
from typing import Any


MAX_SOURCE_BYTES = 64 * 1024
SUPPORTED_LANGUAGES = {
    "python", "javascript", "typescript", "jsx", "tsx", "java", "go",
    "rust", "c", "cpp", "csharp", "ruby", "php", "sql", "shell",
}

_SECRET_PATTERNS = (
    ("GENSEC001", re.compile(r"(?i)\b(?:api[_-]?key|secret|password|token)\s*[:=]\s*['\"][^'\"]{12,}['\"]")),
    ("GENSEC002", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)
_JS_RULES = (
    ("JSSEC001", re.compile(r"\beval\s*\("), "high", "Dynamic eval executes source text and can enable code injection."),
    ("JSSEC002", re.compile(r"\.innerHTML\s*="), "high", "Assigning untrusted data to innerHTML can introduce DOM XSS."),
    ("JSSEC003", re.compile(r"\bnew\s+Function\s*\("), "high", "The Function constructor dynamically compiles source text."),
    ("JSSEC004", re.compile(r"\b(?:exec|execSync|spawn)\s*\("), "medium", "Review process execution arguments and trust boundaries."),
)
_PY_RULES = (
    ("PYSEC001", re.compile(r"\beval\s*\("), "high", "eval executes dynamically supplied Python expressions."),
    ("PYSEC002", re.compile(r"\bexec\s*\("), "high", "exec executes dynamically supplied Python statements."),
    ("PYSEC003", re.compile(r"\bshell\s*=\s*True\b"), "high", "Shell-enabled subprocess calls require strict argument and input controls."),
    ("PYSEC004", re.compile(r"\bpickle\.loads?\s*\("), "high", "Unpickling untrusted data can execute arbitrary code."),
    ("PYSEC005", re.compile(r"\byaml\.load\s*\("), "medium", "Use a safe YAML loader for untrusted documents."),
    ("PYSEC006", re.compile(r"\bverify\s*=\s*False\b"), "medium", "Disabling TLS certificate verification permits interception."),
)


class CodeAnalysisError(ValueError):
    """Source input or analysis request is invalid."""


def _validate_filename(filename: str) -> str:
    if not isinstance(filename, str) or not 1 <= len(filename.strip()) <= 255:
        raise CodeAnalysisError("filename must contain 1-255 characters")
    name = filename.strip()
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or "\x00" in name or any(ord(c) < 32 for c in name):
        raise CodeAnalysisError("filename must be a safe relative path")
    return name


def analyze_source(code: str, filename: str, language: str) -> dict[str, Any]:
    """Return reproducible static findings and a digest; never execute source."""
    if not isinstance(code, str) or not code:
        raise CodeAnalysisError("code must be non-empty text")
    encoded = code.encode("utf-8")
    if len(encoded) > MAX_SOURCE_BYTES:
        raise CodeAnalysisError(f"code exceeds the {MAX_SOURCE_BYTES}-byte analysis limit")
    safe_filename = _validate_filename(filename)
    if not isinstance(language, str):
        raise CodeAnalysisError("language must be text")
    normalized_language = language.strip().lower()
    aliases = {"py": "python", "js": "javascript", "ts": "typescript", "c++": "cpp", "c#": "csharp", "sh": "shell", "bash": "shell"}
    normalized_language = aliases.get(normalized_language, normalized_language)
    if normalized_language not in SUPPORTED_LANGUAGES:
        raise CodeAnalysisError("unsupported language")

    findings: list[dict[str, Any]] = []

    def add(rule_id: str, severity: str, line: int, column: int, message: str) -> None:
        findings.append({
            "rule_id": rule_id,
            "severity": severity,
            "line": max(1, line),
            "column": max(1, column),
            "message": message,
        })

    lines = code.splitlines()
    for rule_id, pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(code):
            line = code.count("\n", 0, match.start()) + 1
            column = match.start() - code.rfind("\n", 0, match.start())
            add(rule_id, "high", line, column, "Possible hard-coded credential; rotate exposed secrets and load them from a secret store.")

    if normalized_language == "python":
        try:
            tree = ast.parse(code, filename=safe_filename)
        except SyntaxError as exc:
            add("PY0001", "error", exc.lineno or 1, exc.offset or 1, "Python source contains a syntax error.")
        else:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = node.func.id if isinstance(node.func, ast.Name) else (
                        node.func.attr if isinstance(node.func, ast.Attribute) else ""
                    )
                    if name == "eval":
                        add("PYSEC001", "high", node.lineno, node.col_offset + 1, "eval executes dynamically supplied Python expressions.")
                    elif name == "exec":
                        add("PYSEC002", "high", node.lineno, node.col_offset + 1, "exec executes dynamically supplied Python statements.")
                    elif name in {"loads", "load"} and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "pickle":
                        add("PYSEC004", "high", node.lineno, node.col_offset + 1, "Unpickling untrusted data can execute arbitrary code.")
                    elif name == "load" and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "yaml":
                        safe_loader = any(keyword.arg == "Loader" and isinstance(keyword.value, ast.Attribute) and keyword.value.attr in {"SafeLoader", "CSafeLoader"} for keyword in node.keywords)
                        if not safe_loader:
                            add("PYSEC005", "medium", node.lineno, node.col_offset + 1, "Use a safe YAML loader for untrusted documents.")
                    if isinstance(node.func, ast.Attribute) and node.func.attr in {"run", "Popen", "call", "check_call", "check_output"} and any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords):
                        add("PYSEC003", "high", node.lineno, node.col_offset + 1, "Shell-enabled subprocess calls require strict argument and input controls.")
                    if isinstance(node.func, ast.Attribute) and node.func.attr in {"get", "post", "put", "delete", "request"} and any(k.arg == "verify" and isinstance(k.value, ast.Constant) and k.value.value is False for k in node.keywords):
                        add("PYSEC006", "medium", node.lineno, node.col_offset + 1, "Disabling TLS certificate verification permits interception.")
    elif normalized_language in {"javascript", "typescript", "jsx", "tsx"}:
        for rule_id, pattern, severity, message in _JS_RULES:
            for match in pattern.finditer(code):
                line = code.count("\n", 0, match.start()) + 1
                column = match.start() - code.rfind("\n", 0, match.start())
                add(rule_id, severity, line, column, message)

    # Deterministic ordering and de-duplication; no inferred scores or rewrites.
    unique = {(f["rule_id"], f["line"], f["column"], f["message"]): f for f in findings}
    ordered = sorted(unique.values(), key=lambda f: (f["line"], f["column"], f["rule_id"]))
    return {
        "filename": safe_filename,
        "language": normalized_language,
        "source_sha256": hashlib.sha256(encoded).hexdigest(),
        "source_bytes": len(encoded),
        "line_count": len(lines),
        "findings": ordered,
        "analysis_mode": "static_findings_only",
        "source_executed": False,
        "source_modified": False,
        "scores": None,
    }
