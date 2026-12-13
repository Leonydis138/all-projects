# OMNIS Cloudflare edge proxy

This directory contains the version-controlled source for the deployed
`omnis-edge` Worker. It corresponds to Cloudflare Worker version 5, deployed
to 100% traffic on 2026-12-13 in the secondary account
`greylingjuanlouw@gmail.com`.

## Routing and security invariants

- The only upstream origin is
  `https://omnis-api-p51m.onrender.com`.
- The upstream URL is constructed from a fixed URL object. The request path
  and query are assigned as components, and the final origin is checked before
  any fetch.
- Authority-override paths (`//`, triple slash, encoded slash/backslash),
  malformed percent encodings, backslashes, and control characters are
  rejected with HTTP 400.
- Only the explicit header allowlist is forwarded. Cookies, arbitrary headers,
  and caller-supplied forwarding headers are not forwarded.
- `Authorization` and `x-omnis-tenant` are preserved for OMNIS authentication.
- Redirects are not followed by the Worker. Request bodies remain streamed.
- Responses are marked `no-store` and `nosniff`.

There are no Worker secrets or resource bindings. The proxy does not improve
the availability of the Render origin; the Render Free service can still spin
down while idle.

## Local security tests

Requires Node.js 22 or newer:

```bash
node --test worker.test.mjs
```

The tests stub `fetch`; they do not send requests to the internet or require
Cloudflare credentials.

## Deployment

The Wrangler configuration pins the script name, compatibility date, and
secondary Cloudflare account ID. After code review, deploy with:

```bash
npx wrangler deploy --config wrangler.toml
```

The Wrangler file keeps the production workers.dev endpoint enabled while preview URLs remain disabled. It also versions the observability posture:
invocation logs persisted at 100% sampling, query-string redaction enabled,
traces disabled, and Logpush disabled. After deployment, verify these settings
in the Cloudflare API/dashboard and confirm the Worker remains at the intended
traffic allocation. Do not add secrets or broaden the forwarded-header
allowlist without a security review.
