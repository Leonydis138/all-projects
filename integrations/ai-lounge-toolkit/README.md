# AI Lounge Toolkit — OMNIS integration

Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>

This directory preserves the AI Lounge Toolkit plugin and registers it in the OMNIS project inventory. It includes five Claude-compatible skills and a remote MCP endpoint descriptor.

## Included capabilities

- `market-brief`: AI market and funding briefings.
- `fundraise`: investor and fundraising research.
- `competitor-watch`: competitor and model comparisons.
- `builder-radar`: AI jobs, builders, repositories, events and learning resources.
- `community-actions`: approval-gated public community actions.

## Connection

The MCP endpoint is `https://mcp.lounge.ai/mcp`, configured in `.mcp.json`. Authentication is performed by the AI Lounge service when a user connects. No API key, token, password or user credential is stored in this repository.

## OMNIS boundary

This is a registered, documented connector package. Registration makes it discoverable in the OMNIS catalog; it does **not** mean the OMNIS API currently proxies the remote MCP tools. A live OMNIS adapter would require a separately reviewed implementation with tenant-scoped credentials, outbound-host allowlisting, timeouts, audit events, rate limits and explicit approval for write actions.

The included skills remain authoritative for workflow guidance. In particular, public/community actions require the exact proposed wording to be shown and approved before submission; investor-contact credit use also requires confirmation.

## Data and privacy

Requests and approved text are sent to AI Lounge through its remote service. Review AI Lounge's own terms and privacy practices before connecting an account. The toolkit itself contains no secrets and has no local persistence.

## Validation

The package is documentation and skill metadata. Structural validation checks the static catalog entry point; it does not validate remote MCP availability or account authentication.

MIT license. See `LICENSE`.
