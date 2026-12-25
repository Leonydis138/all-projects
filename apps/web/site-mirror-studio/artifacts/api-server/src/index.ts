import app from "./app";
import { logger } from "./lib/logger";
import { shutdownMirrorJobs } from "./lib/mirror-jobs";

const rawPort = process.env["PORT"];

if (!rawPort) {
  throw new Error(
    "PORT environment variable is required but was not provided.",
  );
}

const port = Number(rawPort);

if (Number.isNaN(port) || port <= 0) {
  throw new Error(`Invalid PORT value: "${rawPort}"`);
}

// Do not resume persisted crawls until every outbound browser connection is
// routed through a connection-pinned SSRF enforcement layer.

const server = app.listen(port, (err) => {
  if (err) {
    logger.error({ err }, "Error listening on port");
    process.exit(1);
  }

  logger.info({ port }, "Server listening");
});

let shuttingDown = false;

async function shutdown(signal: string): Promise<void> {
  if (shuttingDown) return;
  shuttingDown = true;
  logger.info({ signal }, "Shutting down");

  const forceExit = setTimeout(() => {
    logger.warn("Forcing exit after shutdown timeout");
    process.exit(1);
  }, 10_000);
  forceExit.unref();

  server.close();
  await shutdownMirrorJobs().catch((err) => {
    logger.error({ err }, "Error while closing mirror jobs during shutdown");
  });

  clearTimeout(forceExit);
  process.exit(0);
}

process.on("SIGTERM", () => void shutdown("SIGTERM"));
process.on("SIGINT", () => void shutdown("SIGINT"));
