#!/usr/bin/env python3
"""Read-only OMNIS improvement-loop inventory for CircleCI.

This script reads public GitHub repository metadata only. It never writes to GitHub,
executes repository-provided commands, or reads credentials.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

OWNER = "Leonydis138"
REPO = "all-projects"
API = f"https://api.github.com/repos/{OWNER}/{REPO}"
OUT = Path("/tmp/omnis-improvement-inspection")
OUT.mkdir(parents=True, exist_ok=True)


def api_get(path: str):
    request = urllib.request.Request(
        API + path,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "OMNIS-CircleCI-ReadOnly-Inspection",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


_BIDI_CONTROLS = frozenset(
    "\\u061c\\u200e\\u200f\\u202a\\u202b\\u202c\\u202d\\u202e"
    "\\u2066\\u2067\\u2068\\u2069"
)
_MARKDOWN_SPECIAL = re.compile(r"([\\\\\\x60*_{}\\[\\]()#+.!|>~-])")


def safe_title(value: object) -> str:
    """Normalize untrusted titles before including them in inspection evidence."""
    normalized = re.sub(r"[\\r\\n\\t]+", " ", str(value or ""))
    cleaned = []
    for character in normalized:
        if unicodedata.category(character) == "Cc":
            if character.isspace():
                cleaned.append(" ")
            continue
        if character in _BIDI_CONTROLS:
            continue
        cleaned.append(character)
    return re.sub(r"\\s+", " ", "".join(cleaned)).strip()[:160]


def markdown_title(value: object) -> str:
    """Escape a sanitized title for the Markdown summary."""
    return _MARKDOWN_SPECIAL.sub(r"\\\\\\1", safe_title(value))


def main() -> int:
    started = time.monotonic()
    try:
        pulls = api_get("/pulls?state=open&per_page=100&sort=updated&direction=desc")
        issues = api_get("/issues?state=open&labels=omnis-improvement&per_page=50&sort=created&direction=asc")
        commits = api_get("/commits?sha=main&per_page=10")
        backlog = [item for item in issues if "pull_request" not in item]
        payload = {
            "repository": f"{OWNER}/{REPO}",
            "branch": os.environ.get("CIRCLE_BRANCH"),
            "commit_sha": os.environ.get("CIRCLE_SHA1"),
            "circleci": {
                "build_url": os.environ.get("CIRCLE_BUILD_URL"),
                "workflow_id": os.environ.get("CIRCLE_WORKFLOW_ID"),
                "job": os.environ.get("CIRCLE_JOB"),
                "build_num": os.environ.get("CIRCLE_BUILD_NUM"),
            },
            "inspected_at": datetime.now(timezone.utc).isoformat(),
            "default_branch_head": commits[0]["sha"] if commits else None,
            "open_pull_requests": [
                {"number": p["number"], "title": safe_title(p["title"]), "url": p["html_url"],
                 "draft": p.get("draft", False), "head_sha": p["head"]["sha"]}
                for p in pulls[:100]
            ],
            "improvement_backlog": [
                {"number": i["number"], "title": safe_title(i["title"]), "url": i["html_url"]}
                for i in backlog[:10]
            ],
            "counts": {"open_pull_requests": len(pulls), "improvement_backlog": len(backlog)},
            "safety": {
                "read_only": True,
                "model_calls": False,
                "repository_writes": False,
                "generated_code_execution": False,
                "merge_or_deploy": False,
                "production_worker_execution": False,
                "circleci_is_authoritative_ci": True,
            },
            "duration_seconds": round(time.monotonic() - started, 3),
        }
        (OUT / "inspection.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

        lines = [
            "# OMNIS continuous-improvement inspection",
            "",
            f"- Repository: {OWNER}/{REPO}",
            f"- CircleCI build: {payload['circleci']['build_url'] or 'unavailable'}",
            f"- Workflow ID: {payload['circleci']['workflow_id'] or 'unavailable'}",
            f"- Source SHA: {payload['commit_sha'] or 'unavailable'}",
            f"- Default-branch head: {payload['default_branch_head'] or 'unavailable'}",
            f"- Inspected at: {payload['inspected_at']}",
            f"- Open pull requests: {len(pulls)}",
            f"- Open issues labelled `omnis-improvement`: {len(backlog)}",
            "",
            "## Improvement backlog",
        ]
        if not backlog:
            lines.append("- No open issue with the `omnis-improvement` label.")
        else:
            for item in backlog[:10]:
                lines.append(f"- #{item['number']} — {markdown_title(item['title'])} ({item['html_url']})")
        lines.extend(["", "## Existing open pull requests"])
        for item in pulls[:15]:
            draft = "[draft] " if item.get("draft") else ""
            lines.append(
                f"- #{item['number']} {draft}{markdown_title(item['title'])} — {item['head']['sha']}"
            )
        lines.extend([
            "",
            "## Safety boundary",
            "- Read-only public GitHub API inspection; no model calls or repository writes.",
            "- No generated code or repository commands were executed.",
            "- No branches, pull requests, merges, deployments, or migrations were created.",
            "- CircleCI remains the authoritative CI pipeline.",
            "- Production worker execution remains disabled.",
        ])
        (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return 0
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, TypeError) as exc:
        error = {"error": type(exc).__name__, "message": str(exc)[:500],
                 "inspected_at": datetime.now(timezone.utc).isoformat()}
        (OUT / "inspection-error.json").write_text(json.dumps(error, indent=2) + "\n", encoding="utf-8")
        print(f"OMNIS read-only inspection failed: {error['error']}: {error['message']}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
