#!/usr/bin/env python3
"""
OMNIS live acceptance probe (Phase 0 / Phase 1 gate checks)

Created: 2026-12-01

Probes the REAL deployed OMNIS API. No mock data, no simulation.
Every result is PASS / FAIL / SKIP with the observed evidence, so the
status labels stay conservative (implemented != deployed != accepted).

Usage:
  python3 omnis_live_probe.py
  python3 omnis_live_probe.py --origin https://your-frontend.vercel.app

Optional tenant check (token is read from the environment ONLY, never
from argv, never printed, never logged):
  export OMNIS_TENANT=<tenant-id>
  export OMNIS_TOKEN=<tenant bearer token>
  python3 omnis_live_probe.py

Exit code: 0 if no FAIL, 1 otherwise. Stdlib only.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_API = "https://omnis-api-p51m.onrender.com"
DEFAULT_ORIGIN = "https://all-projects-gamma-two.vercel.app"
EXPECTED_MAIN = os.environ.get("OMNIS_EXPECTED_COMMIT", "").strip()

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never forward a tenant bearer token to an HTTP redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler())

results = []


def record(name, status, evidence):
    results.append((name, status, evidence))
    print(f"[{status:4}] {name}\n       {evidence}")


def request(method, url, headers=None, timeout=60):
    req = urllib.request.Request(url, method=method, headers=headers or {})
    start = time.monotonic()
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            body = resp.read(65536)
            return resp.status, dict(resp.headers), body, time.monotonic() - start
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read(65536), time.monotonic() - start
    except Exception as e:  # network, DNS, timeout
        return None, {}, str(e).encode(), time.monotonic() - start


def lower(h):
    return {k.lower(): v for k, v in h.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--origin", default=DEFAULT_ORIGIN)
    args = ap.parse_args()
    api = args.api.rstrip("/")

    # 1. Health + cold-start latency (Render Free can sleep)
    code, hdrs, body, secs = request("GET", f"{api}/health")
    if code == 200:
        record("API health", "PASS", f"HTTP 200 in {secs:.1f}s"
               + (" (slow: likely cold start)" if secs > 10 else ""))
        try:
            data = json.loads(body)
            record("Health payload", "PASS", json.dumps(data)[:300])
            commit = str(data.get("commit") or "")
            if commit and EXPECTED_MAIN:
                ok = commit.startswith(EXPECTED_MAIN[:7])
                record("Deployed commit vs main", "PASS" if ok else "FAIL",
                       f"reported {commit[:12]}, expected {EXPECTED_MAIN[:12]}")
            elif commit:
                record("Deployed commit vs main", "SKIP",
                       "OMNIS_EXPECTED_COMMIT not set; provide the current main SHA for an authoritative comparison")
            else:
                record("Deployed commit vs main", "SKIP",
                       "no commit in /health; redeploy the API with commit metadata enabled")
        except ValueError:
            record("Health payload", "SKIP", "non-JSON body")
    else:
        record("API health", "FAIL", f"status={code} after {secs:.1f}s: {body[:200]!r}")

    # 2. CORS preflight from the real frontend origin
    code, hdrs, body, _ = request("OPTIONS", f"{api}/v1/identity/me", {
        "Origin": args.origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization,x-omnis-tenant",
    })
    h = lower(hdrs)
    allow = h.get("access-control-allow-origin")
    if code in (200, 204) and allow in (args.origin, "*"):
        record("CORS preflight", "PASS", f"HTTP {code}, allow-origin={allow}")
        needed = {"authorization", "x-omnis-tenant"}
        got = {x.strip().lower() for x in h.get("access-control-allow-headers", "").split(",")}
        record("CORS allowed headers", "PASS" if needed <= got or "*" in got else "FAIL",
               f"allow-headers={h.get('access-control-allow-headers')}")
    else:
        record("CORS preflight", "FAIL",
               f"HTTP {code}, allow-origin={allow}, body={body[:120]!r}. "
               "Append this exact origin to OMNIS_CORS_ORIGINS (keep existing ones).")

    # 3. CORS negative test: an unlisted origin must be rejected
    code, hdrs, _, _ = request("OPTIONS", f"{api}/v1/identity/me", {
        "Origin": "https://not-allowed.invalid",
        "Access-Control-Request-Method": "GET",
    })
    leaked = lower(hdrs).get("access-control-allow-origin")
    record("CORS rejects unlisted origin", "PASS" if not leaked else "FAIL",
           f"HTTP {code}, allow-origin={leaked}")

    # 4. Unauthenticated access must be refused
    code, _, _, _ = request("GET", f"{api}/v1/audit")
    record("Unauthenticated /v1/audit refused", "PASS" if code in (401, 403) else "FAIL",
           f"HTTP {code}")

    # 5. Optional authenticated tenant identity check
    tenant, token = os.environ.get("OMNIS_TENANT"), os.environ.get("OMNIS_TOKEN")
    if tenant and token:
        code, _, body, _ = request("GET", f"{api}/v1/identity/me", {
            "Authorization": f"Bearer {token}",
            "X-OMNIS-Tenant": tenant,
            "Origin": args.origin,
        })
        record("Tenant identity", "PASS" if code == 200 else "FAIL",
               f"HTTP {code}" + (f" {body[:160]!r}" if code != 200 else ""))
    else:
        record("Tenant identity", "SKIP", "OMNIS_TENANT / OMNIS_TOKEN not set")

    fails = sum(1 for _, s, _ in results if s == "FAIL")
    print(f"\nSummary: {sum(s=='PASS' for _,s,_ in results)} pass, "
          f"{fails} fail, {sum(s=='SKIP' for _,s,_ in results)} skip")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
