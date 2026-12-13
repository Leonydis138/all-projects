# OMNIS Cloudflare edge proxy

This Worker is a deliberately thin proxy to the canonical OMNIS API:

- Fixed upstream: `https://omnis-api-p51m.onrender.com`
- Worker name: `omnis-edge`
- No application data, tenant credentials, or API secrets are stored in this Worker.
- The upstream origin is a constant. Incoming paths are assigned to the fixed URL's `pathname`, never resolved as URL references.
- Network-path references, encoded leading double slashes, backslashes, malformed percent escapes, and control characters are rejected.
- Only the browser CORS headers and OMNIS bearer/tenant authentication headers are forwarded. Cookies and arbitrary headers are dropped.
- Responses are marked `no-store` and receive `X-Content-Type-Options: nosniff`.

## Tests

Run with Node.js 20 or newer:

```sh
node --test merged/platform/cloudflare/omnis-edge/worker.test.mjs
```

The tests verify rejection of the origin-override payloads and ensure normal API requests retain the required Authorization and X-OMNIS-Tenant headers without forwarding cookies or arbitrary headers.

## Deployment

Deploy only after review and tests:

```sh
npx wrangler deploy --config merged/platform/cloudflare/omnis-edge/wrangler.toml
```

The production deployment must remain on the secondary Cloudflare account that owns the existing `omnis-edge` Worker. Keep observability query-string redaction enabled and invocation logs enabled. Do not add credentials as plain-text bindings.
