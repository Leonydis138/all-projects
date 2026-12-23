import express, { type Express, type NextFunction, type Request, type Response } from "express";
import cors from "cors";
import helmet from "helmet";
import pinoHttp from "pino-http";
import router from "./routes";
import healthRouter from "./routes/health";
import { logger } from "./lib/logger";

const app: Express = express();

// Replit's public endpoint sits behind one forwarding proxy. Trusting exactly
// that hop lets express-rate-limit use the real client address without
// allowing arbitrary user-supplied proxy chains to influence the key.
app.set("trust proxy", 1);

app.use(
  helmet({
    // This process only ever serves a JSON API (the frontend is a
    // separately-built static site), so a strict CSP with no HTML
    // rendering surface is safe here and blocks nothing legitimate.
    contentSecurityPolicy: {
      directives: { defaultSrc: ["'none'"] },
    },
    crossOriginResourcePolicy: { policy: "same-site" },
  }),
);
app.use(
  pinoHttp({
    logger,
    serializers: {
      req(req) {
        return {
          id: req.id,
          method: req.method,
          url: req.url?.split("?")[0],
        };
      },
      res(res) {
        return {
          statusCode: res.statusCode,
        };
      },
    },
  }),
);
const allowedOrigins = (process.env["SITE_MIRROR_ALLOWED_ORIGINS"] ?? "")
  .split(",")
  .map((origin) => origin.trim())
  .filter((origin) => origin && origin !== "*");

app.use(cors({
  origin: allowedOrigins,
  credentials: false,
  methods: ["GET", "POST", "OPTIONS"],
  allowedHeaders: ["Content-Type", "Authorization"],
}));
app.use(express.json({ inflate: false, limit: "256kb" }));
app.use(express.urlencoded({ extended: true, inflate: false, limit: "256kb" }));

// Health checks remain public. Mirror operations are intentionally disabled
// until authenticated tenant identity, per-job ownership, and connection-pinned
// outbound networking are implemented together. DNS preflight alone is not an
// SSRF boundary because Chromium performs its own DNS resolution.
app.use("/api", healthRouter);
app.use("/api", (_req: Request, res: Response) => {
  res.status(503).json({
    error: "Site Mirror operations are temporarily unavailable pending tenant authentication and SSRF-safe egress.",
  });
});

// Keep the route tree mounted only behind the fail-closed gate so adding a new
// route cannot accidentally expose it before the security boundary is complete.
app.use("/api", router);

app.use((_req: Request, res: Response) => {
  res.status(404).json({ error: "Not found." });
});

// Centralized fallback: express.json() throws on malformed bodies before a
// route handler ever runs, and any handler that forgets its own try/catch
// would otherwise crash the process instead of returning a clean 500.
app.use((err: unknown, req: Request, res: Response, _next: NextFunction) => {
  req.log?.error({ err }, "Unhandled request error");
  if (res.headersSent) return;
  const status = (err as { status?: number; statusCode?: number })?.status ??
    (err as { statusCode?: number })?.statusCode ??
    500;
  res.status(status).json({ error: status === 400 ? "Malformed request." : "Something went wrong." });
});

export default app;
