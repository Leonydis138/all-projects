const ORIGIN = "https://omnis-api-p51m.onrender.com";
const ORIGIN_URL = new URL(ORIGIN);
const BACKSLASH = String.fromCharCode(92);

// Forward only the headers required for browser CORS and OMNIS authentication.
// In particular, never forward Cookie or arbitrary caller-controlled headers.
const ALLOWED_HEADERS = [
  "accept",
  "accept-language",
  "authorization",
  "content-type",
  "origin",
  "x-omnis-tenant",
  "x-request-id",
  "x-correlation-id",
  "access-control-request-method",
  "access-control-request-headers"
];

export default {
  async fetch(request) {
    const incoming = new URL(request.url);
    const rawPath = incoming.pathname;
    let decodedPath;
    try {
      decodedPath = decodeURIComponent(rawPath);
    } catch {
      return new Response("Bad Request", { status: 400 });
    }

    const hasControl = Array.from(decodedPath).some((character) => {
      const code = character.charCodeAt(0);
      return code <= 31 || code === 127;
    });
    if (
      rawPath.startsWith("//") ||
      decodedPath.startsWith("//") ||
      rawPath.includes(BACKSLASH) ||
      decodedPath.includes(BACKSLASH) ||
      hasControl
    ) {
      return new Response("Bad Request", { status: 400 });
    }

    // Start from the fixed origin, then set path/query as components. Never
    // resolve a request-controlled URL reference against the origin string.
    const upstream = new URL(ORIGIN);
    upstream.pathname = rawPath;
    upstream.search = incoming.search;
    upstream.hash = "";
    if (upstream.origin !== ORIGIN_URL.origin) {
      return new Response("Bad Request", { status: 400 });
    }

    const headers = new Headers();
    for (const name of ALLOWED_HEADERS) {
      const value = request.headers.get(name);
      if (value !== null) headers.set(name, value);
    }
    headers.set("x-forwarded-host", incoming.host);
    headers.set("x-forwarded-proto", incoming.protocol.slice(0, -1));

    const init = { method: request.method, headers, redirect: "manual" };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = request.body;
      // Required by Node's Fetch implementation for ReadableStream bodies;
      // harmless in the Workers runtime and preserves streaming semantics.
      init.duplex = "half";
    }

    const response = await fetch(new Request(upstream.toString(), init));
    const out = new Response(response.body, response);
    out.headers.set("x-omnis-edge", "cloudflare");
    out.headers.set("cache-control", "no-store");
    out.headers.set("x-content-type-options", "nosniff");
    return out;
  }
};
