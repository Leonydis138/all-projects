import { createHash, randomUUID } from "node:crypto";
import { promises as fs } from "node:fs";
import { createReadStream, createWriteStream } from "node:fs";
import { spawn, spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { lookup } from "node:dns/promises";
import net from "node:net";
import { pipeline } from "node:stream/promises";
import { URL } from "node:url";
import puppeteer, { type Browser, type HTTPRequest, type Page } from "puppeteer";
import archiver from "archiver";
import { Client as ObjectStorageClient } from "@replit/object-storage";
import { logger } from "./logger";
import {
  deletePersistedMirrorJob,
  listPersistedMirrorJobs,
  persistMirrorJob,
  type MirrorJobConfigSnapshot,
  type MirrorJobProgressSnapshot,
} from "./mirror-repository";

const require = createRequire(import.meta.url);
const unzipper = require("unzipper") as {
  Parse: (options?: { forceStream?: boolean }) => NodeJS.ReadWriteStream;
  Open: { file: (file: string) => Promise<{ entries: Array<{ path: string; type: string }> }> };
};

export type MirrorStatus =
  | "queued"
  | "running"
  | "completed"
  | "completed_with_warnings"
  | "failed"
  | "cancelled";

export type MirrorOutcomeStatus = "saved" | "skipped" | "failed";

export type MirrorOutcome = {
  kind: "page" | "asset";
  url: string;
  status: MirrorOutcomeStatus;
  httpStatus: number | null;
  contentType: string | null;
  finalUrl: string | null;
  archivePath: string | null;
  reason: string | null;
  attempts: number;
  bytes: number;
  updatedAt: string;
};

export type MirrorJobRecord = {
  id: string;
  url: string;
  status: MirrorStatus;
  pagesFound: number;
  pagesDownloaded: number;
  pagesSkipped: number;
  pagesFailed: number;
  assetsDownloaded: number;
  assetsSkipped: number;
  assetsFailed: number;
  bytesDownloaded: number;
  maxPages: number;
  requestDelayMs: number;
  respectRobotsTxt: boolean;
  maxDepth: number;
  includeAssets: boolean;
  pathPrefix: string;
  excludePaths: string[];
  timeoutMs: number;
  maxTotalBytes: number;
  maxAssetBytes: number;
  currentUrl: string | null;
  progressPhase: "queued" | "discovering" | "saving" | "downloading_assets" | "rewriting" | "packaging";
  message: string | null;
  createdAt: Date;
  startedAt: Date | null;
  completedAt: string | null;
  outputDir: string;
  archiveKey: string | null;
  archiveBytes: number | null;
  archiveFile: string | null;
  archiveStorageFailed: boolean;
  cancelRequested: boolean;
  browser: Browser | null;
  downloadedAssets: Set<string>;
  savedPages: Set<string>;
  outcomes: Map<string, MirrorOutcome>;
  discoveredUrls: Set<string>;
  redirects: Map<string, string>;
  discoveredDepths: Map<string, number>;
  events: Array<{ at: string; type: string; message: string; url?: string | null }>;
  timedOut: boolean;
  sizeLimitReached: boolean;
};

export type MirrorArchiveManifest = {
  schemaVersion: number;
  jobId: string;
  sourceUrl: string;
  configuration: Record<string, unknown>;
  summary: Record<string, unknown>;
  redirects: Record<string, string>;
  outcomes: MirrorOutcome[];
};

const MIRROR_USER_AGENT = "SiteMirror/1.0 (authorized archive)";
const NAV_TIMEOUT_MS = 30_000;
const BROWSER_INSTALL_TIMEOUT_MS = 120_000;

// Resource types we let the browser skip while navigating: we don't need a
// visual render, only the DOM, and every asset we care about is fetched
// separately (and size/scope checked) by downloadAsset(). Scripts stay on so
// client-rendered pages still produce a real DOM.
const BLOCKED_RESOURCE_TYPES = new Set(["image", "media", "font", "stylesheet"]);

const jobs = new Map<string, MirrorJobRecord>();
const tempRoot = path.join(os.tmpdir(), "site-mirror-jobs");
let browserReadyPromise: Promise<string> | undefined;
const persistenceTimers = new Map<string, NodeJS.Timeout>();
const previewExtractionPromises = new Map<string, Promise<string>>();
const useObjectStorage = process.env.NODE_ENV === "production";
let objectStorage: ObjectStorageClient | null = null;

function getObjectStorage(): ObjectStorageClient {
  if (!objectStorage) objectStorage = new ObjectStorageClient();
  return objectStorage;
}

function findSystemBrowser(): string | undefined {
  const candidates = [
    process.env["PUPPETEER_EXECUTABLE_PATH"],
    process.env["CHROME_BIN"],
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
  ].filter((candidate): candidate is string => Boolean(candidate));

  for (const candidate of candidates) {
    try {
      const result = spawnSync("test", ["-x", candidate], { stdio: "ignore" });
      if (result.status === 0) return candidate;
    } catch {
      // Keep looking; the deployment may expose only one browser location.
    }
  }

  for (const command of ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"]) {
    try {
      const result = spawnSync("which", [command], { encoding: "utf8" });
      if (result.status === 0 && result.stdout.trim()) return result.stdout.trim();
    } catch {
      // Keep looking.
    }
  }

  return undefined;
}

async function ensureBrowserAvailable(): Promise<string> {
  if (!browserReadyPromise) {
    browserReadyPromise = (async () => {
      try {
        await fs.access(puppeteer.executablePath());
        return puppeteer.executablePath();
      } catch {
        const systemBrowser = findSystemBrowser();
        if (systemBrowser) {
          logger.info({ executablePath: systemBrowser }, "Using system browser for mirror jobs");
          return systemBrowser;
        }
        logger.info("Chrome is unavailable; installing it for mirror jobs");
        await new Promise<void>((resolve, reject) => {
          const installer = spawn(
            "pnpm",
            [
              "--filter",
              "@workspace/api-server",
              "exec",
              "puppeteer",
              "browsers",
              "install",
              "chrome",
            ],
            {
              cwd: process.cwd(),
              stdio: ["ignore", "ignore", "pipe"],
              env: {
                ...process.env,
                PUPPETEER_SKIP_DOWNLOAD: "false",
              },
            },
          );
          let errorOutput = "";
          let settled = false;
          const timeout = setTimeout(() => {
            installer.kill("SIGTERM");
            if (!settled) {
              settled = true;
              reject(new Error("Chrome installation timed out after two minutes."));
            }
          }, BROWSER_INSTALL_TIMEOUT_MS);
          const finish = (callback: () => void) => {
            if (settled) return;
            settled = true;
            clearTimeout(timeout);
            callback();
          };
          installer.stderr.on("data", (chunk: Buffer) => {
            errorOutput += chunk.toString();
          });
          installer.once("error", (error) => {
            finish(() => reject(error));
          });
          installer.once("close", (code) => {
            if (code === 0) {
              finish(resolve);
            } else {
              finish(() =>
                reject(
                  new Error(
                    `Chrome could not be installed automatically.${errorOutput.trim() ? ` ${errorOutput.trim()}` : ""}`,
                  ),
                ),
              );
            }
          });
        });
        await fs.access(puppeteer.executablePath());
        logger.info("Chrome is ready for mirror jobs");
        return puppeteer.executablePath();
      }
    })().catch((error) => {
      browserReadyPromise = undefined;
      throw error;
    });
  }
  return browserReadyPromise;
}

// --- Tunables (env-overridable, with safe defaults and hard ceilings) -----

function envNumber(name: string, fallback: number): number {
  const raw = process.env[name];
  if (!raw) return fallback;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

const MAX_CONCURRENT_JOBS = envNumber("MIRROR_MAX_CONCURRENT_JOBS", 3);
const ASSET_DOWNLOAD_CONCURRENCY = envNumber("MIRROR_ASSET_CONCURRENCY", 4);
const DEFAULT_JOB_TIMEOUT_MS = envNumber("MIRROR_DEFAULT_TIMEOUT_MS", 15 * 60 * 1000);
const MAX_JOB_TIMEOUT_MS = envNumber("MIRROR_MAX_TIMEOUT_MS", 60 * 60 * 1000);
const MIN_JOB_TIMEOUT_MS = 60_000;
const DEFAULT_MAX_TOTAL_BYTES = envNumber("MIRROR_DEFAULT_MAX_TOTAL_BYTES", 500 * 1024 * 1024);
const HARD_MAX_TOTAL_BYTES = envNumber("MIRROR_HARD_MAX_TOTAL_BYTES", 2 * 1024 * 1024 * 1024);
const MIN_TOTAL_BYTES = 1024 * 1024;
const MAX_ASSET_BYTES = envNumber("MIRROR_MAX_ASSET_BYTES", 50 * 1024 * 1024);
const JOB_RETENTION_MS = envNumber("MIRROR_JOB_RETENTION_MS", 6 * 60 * 60 * 1000);
const DNS_CACHE_TTL_MS = 5 * 60 * 1000;

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

// --- SSRF protection: address checks + a short-lived DNS safety cache -----
//
// assertSafePublicUrl runs once at job creation. Because DNS can change
// between then and when the browser (or a redirect, or the page's own JS)
// actually makes a request — a classic DNS-rebinding attack — every request
// the browser makes during the crawl is re-validated against the same
// checks via configureRequestInterception below.

function isPrivateAddress(address: string): boolean {
  if (net.isIPv4(address)) {
    const [a, b, c] = address.split(".").map(Number);
    // Reject private, loopback, link-local, carrier-grade NAT, documentation,
    // benchmarking, multicast, reserved, and other non-global IPv4 ranges.
    return (
      a === 0 || a === 10 || a === 127 || a >= 224 ||
      (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) ||
      (a === 192 && b === 0 && c === 0) ||
      (a === 192 && b === 0 && c === 2) ||
      (a === 192 && b === 88 && c === 99) ||
      (a === 192 && b === 168) ||
      (a === 198 && (b === 18 || b === 19)) ||
      (a === 198 && b === 51 && c === 100) ||
      (a === 203 && b === 0 && c === 113)
    );
  }

  if (net.isIPv6(address)) {
    const normalized = address.toLowerCase();
    // Only accept global-unicast 2000::/3. This rejects mapped IPv4,
    // loopback, unspecified, ULA, link-local, multicast and special-use
    // transition/documentation ranges unless explicitly carved out below.
    const firstHextet = Number.parseInt(normalized.split(":")[0] || "0", 16);
    if (firstHextet < 0x2000 || firstHextet > 0x3fff) return true;
    if (normalized.startsWith("2001:db8:") || normalized === "2001:db8") return true;
    if (normalized.startsWith("2001:0000:") || normalized.startsWith("2002:")) return true;
    return false;
  }

  return true;
}

const dnsSafetyCache = new Map<string, { safe: boolean; expiresAt: number }>();

async function isHostnameSafe(hostname: string): Promise<boolean> {
  const key = hostname.toLowerCase();
  const cached = dnsSafetyCache.get(key);
  if (cached && cached.expiresAt > Date.now()) return cached.safe;

  let safe: boolean;
  if (net.isIP(key)) {
    safe = !isPrivateAddress(key);
  } else if (key === "localhost" || key.endsWith(".localhost") || key.endsWith(".local")) {
    safe = false;
  } else {
    try {
      const addresses = await lookup(key, { all: true });
      safe = addresses.length > 0 && !addresses.some(({ address }) => isPrivateAddress(address));
    } catch {
      safe = false;
    }
  }

  dnsSafetyCache.set(key, { safe, expiresAt: Date.now() + DNS_CACHE_TTL_MS });
  return safe;
}

async function assertSafePublicUrl(rawUrl: string): Promise<URL> {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error("Enter a valid website URL.");
  }

  if (!["http:", "https:"].includes(parsed.protocol)) {
    throw new Error("Only HTTP and HTTPS websites are supported.");
  }

  if (parsed.username || parsed.password) {
    throw new Error("URLs with embedded credentials are not supported.");
  }

  const safe = await isHostnameSafe(parsed.hostname);
  if (!safe) {
    throw new Error("The website resolves to a local or private network address, or could not be resolved.");
  }

  parsed.hash = "";
  return parsed;
}

function publicJob(job: MirrorJobRecord) {
  const outcomes = [...job.outcomes.values()];
  const elapsedMs = job.startedAt ? Math.max(1, (job.completedAt ? new Date(job.completedAt).getTime() : Date.now()) - job.startedAt.getTime()) : 0;
  const throughputBytesPerSecond = elapsedMs > 0 ? Math.round((job.bytesDownloaded / elapsedMs) * 1000) : 0;
  const remaining = Math.max(0, job.maxPages - job.pagesDownloaded - job.pagesSkipped - job.pagesFailed);
  const estimatedRemainingMs = throughputBytesPerSecond > 0 && remaining > 0 ? Math.round((remaining * Math.max(1, job.bytesDownloaded / Math.max(1, job.pagesDownloaded))) / throughputBytesPerSecond * 1000) : null;
  const saved = outcomes.filter((outcome) => outcome.status === "saved").length;
  const skipped = outcomes.filter((outcome) => outcome.status === "skipped").length;
  const failed = outcomes.filter((outcome) => outcome.status === "failed").length;
  return {
    id: job.id,
    url: job.url,
    status: job.status,
    pagesFound: job.pagesFound,
    pagesDownloaded: job.pagesDownloaded,
    pagesSkipped: job.pagesSkipped,
    pagesFailed: job.pagesFailed,
    assetsDownloaded: job.assetsDownloaded,
    assetsSkipped: job.assetsSkipped,
    assetsFailed: job.assetsFailed,
    bytesDownloaded: job.bytesDownloaded,
    maxPages: job.maxPages,
    requestDelayMs: job.requestDelayMs,
    respectRobotsTxt: job.respectRobotsTxt,
    maxDepth: job.maxDepth,
    includeAssets: job.includeAssets,
    pathPrefix: job.pathPrefix,
    excludePaths: job.excludePaths,
    timeoutMs: job.timeoutMs,
    maxTotalBytes: job.maxTotalBytes,
    currentUrl: job.currentUrl,
    progressPhase: job.progressPhase,
    message: job.message,
    createdAt: job.createdAt,
    completedAt: job.completedAt,
    archiveAvailable: Boolean(job.archiveKey) && !job.archiveStorageFailed,
    throughputBytesPerSecond,
    estimatedRemainingMs,
    warningCount: skipped + failed,
    errorCount: failed,
    resumable: job.status === "failed" || job.status === "cancelled",
    events: job.events.slice(-100),
    queueSummary: {
      saved,
      skipped,
      failed,
      discovered: job.discoveredUrls.size + job.downloadedAssets.size + outcomes.filter((outcome) => outcome.kind === "asset" && outcome.status !== "saved").length,
      pending: Math.max(0, job.discoveredUrls.size - outcomes.filter((outcome) => outcome.kind === "page").length),
    },
    outcomes,
  };
}

function emitEvent(job: MirrorJobRecord, type: string, message: string, url: string | null = null): void {
  job.events.push({ at: new Date().toISOString(), type, message, url });
  if (job.events.length > 500) job.events.splice(0, job.events.length - 500);
  schedulePersistence(job);
}

function schedulePersistence(job: MirrorJobRecord): void {
  if (persistenceTimers.has(job.id)) return;
  const timer = setTimeout(() => {
    persistenceTimers.delete(job.id);
    void persistMirrorJob(job).catch((error) => {
      logger.warn({ err: error, jobId: job.id }, "Failed to persist mirror job progress");
    });
  }, 250);
  timer.unref?.();
  persistenceTimers.set(job.id, timer);
}

async function persistImmediately(job: MirrorJobRecord): Promise<void> {
  const timer = persistenceTimers.get(job.id);
  if (timer) {
    clearTimeout(timer);
    persistenceTimers.delete(job.id);
  }
  await persistMirrorJob(job);
}

function outcomeKey(kind: MirrorOutcome["kind"], url: string): string {
  return `${kind}:${url}`;
}

function recordOutcome(job: MirrorJobRecord, outcome: Omit<MirrorOutcome, "updatedAt">): void {
  const key = outcomeKey(outcome.kind, outcome.url);
  const previous = job.outcomes.get(key);
  if (previous?.status === "saved" && outcome.status !== "saved") return;

  const next = { ...outcome, updatedAt: new Date().toISOString() };
  job.outcomes.set(key, next);

  if (previous) {
    if (previous.kind === "page") {
      if (previous.status === "skipped") job.pagesSkipped -= 1;
      if (previous.status === "failed") job.pagesFailed -= 1;
    } else {
      if (previous.status === "skipped") job.assetsSkipped -= 1;
      if (previous.status === "failed") job.assetsFailed -= 1;
    }
  }

  if (outcome.kind === "page") {
    if (outcome.status === "skipped") job.pagesSkipped += 1;
    if (outcome.status === "failed") job.pagesFailed += 1;
  } else {
    if (outcome.status === "skipped") job.assetsSkipped += 1;
    if (outcome.status === "failed") job.assetsFailed += 1;
  }
  schedulePersistence(job);
}

function isHtmlContentType(contentType: string | null | undefined): boolean {
  return Boolean(contentType && /(?:text\/html|application\/xhtml\+xml)(?:\s*;|$)/i.test(contentType));
}

function looksLikeHtmlDocument(body: Uint8Array): boolean {
  const sample = Buffer.from(body.subarray(0, 8192))
    .toString("utf8")
    .replace(/^\uFEFF/, "")
    .trimStart()
    .toLowerCase();
  return sample.startsWith("<!doctype html") || /^<html(?:[\s>])/i.test(sample);
}

function isHtmlResponse(contentType: string | null | undefined, body: Uint8Array): boolean {
  if (isHtmlContentType(contentType)) return true;
  return (!contentType || /application\/octet-stream/i.test(contentType)) && looksLikeHtmlDocument(body);
}

function extensionForContentType(contentType: string | null | undefined): string | null {
  const mimeType = contentType?.split(";", 1)[0]?.trim().toLowerCase();
  if (!mimeType) return null;

  const extensions: Record<string, string> = {
    "application/pdf": ".pdf",
    "application/json": ".json",
    "application/ld+json": ".json",
    "application/xml": ".xml",
    "application/xhtml+xml": ".html",
    "application/javascript": ".js",
    "application/wasm": ".wasm",
    "application/zip": ".zip",
    "image/avif": ".avif",
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/svg+xml": ".svg",
    "image/webp": ".webp",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "text/html": ".html",
    "text/css": ".css",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "text/xml": ".xml",
  };
  return extensions[mimeType] ?? ".bin";
}

async function writeArchiveReports(job: MirrorJobRecord): Promise<void> {
  const outcomes = [...job.outcomes.values()].sort((a, b) => a.url.localeCompare(b.url));
  const summary = {
    discovered: job.pagesFound,
    pagesSaved: job.pagesDownloaded,
    pagesSkipped: job.pagesSkipped,
    pagesFailed: job.pagesFailed,
    assetsSaved: job.assetsDownloaded,
    assetsSkipped: job.assetsSkipped,
    assetsFailed: job.assetsFailed,
    bytesDownloaded: job.bytesDownloaded,
    timedOut: job.timedOut,
    sizeLimitReached: job.sizeLimitReached,
  };
  const manifest = {
    schemaVersion: 1,
    jobId: job.id,
    sourceUrl: job.url,
    configuration: {
      maxPages: job.maxPages,
      maxDepth: job.maxDepth,
      includeAssets: job.includeAssets,
      pathPrefix: job.pathPrefix,
      excludePaths: job.excludePaths,
      respectRobotsTxt: job.respectRobotsTxt,
      requestDelayMs: job.requestDelayMs,
      timeoutMs: job.timeoutMs,
      maxTotalBytes: job.maxTotalBytes,
    },
    summary,
    redirects: Object.fromEntries(job.redirects),
    outcomes,
  };
  const report = {
    schemaVersion: 1,
    generatedAt: new Date().toISOString(),
    status: job.status,
    summary,
    warnings: outcomes
      .filter((outcome) => outcome.status !== "saved")
      .map(({ url, kind, status, reason, httpStatus, finalUrl }) => ({
        url,
        kind,
        status,
        reason,
        httpStatus,
        finalUrl,
      })),
  };
  const readme = [
    "Site Mirror archive",
    "",
    `Source: ${job.url}`,
    `Status: ${job.status}`,
    "",
    "Open pages/ for saved HTML documents and assets/ for downloaded resources.",
    "manifest.json contains machine-readable URL and file metadata.",
    "report.json lists skipped and failed resources with reasons.",
    "Only archive sites you own or have explicit permission to copy.",
    "",
  ].join("\n");

  await Promise.all([
    fs.writeFile(path.join(job.outputDir, "manifest.json"), JSON.stringify(manifest, null, 2)),
    fs.writeFile(path.join(job.outputDir, "report.json"), JSON.stringify(report, null, 2)),
    fs.writeFile(path.join(job.outputDir, "README.txt"), readme),
  ]);
}

async function readMirrorArchiveJson<T>(job: MirrorJobRecord, name: string): Promise<T> {
  const file = await getMirrorPreviewFile(job, name);
  return JSON.parse(await fs.readFile(file, "utf8")) as T;
}

export async function getMirrorArchiveManifest(job: MirrorJobRecord): Promise<MirrorArchiveManifest> {
  return readMirrorArchiveJson<MirrorArchiveManifest>(job, "manifest.json");
}

export function getMirrorArchiveFiles(
  manifest: MirrorArchiveManifest,
  options: { search?: string; kind?: string; status?: string } = {},
) {
  const search = options.search?.trim().toLowerCase() ?? "";
  return manifest.outcomes
    .filter((outcome) => outcome.archivePath)
    .filter((outcome) => !options.kind || outcome.kind === options.kind)
    .filter((outcome) => !options.status || outcome.status === options.status)
    .filter((outcome) => {
      if (!search) return true;
      return [outcome.archivePath, outcome.url, outcome.contentType, outcome.reason]
        .filter(Boolean)
        .some((value) => value!.toLowerCase().includes(search));
    })
    .map((outcome) => ({
      path: outcome.archivePath!,
      kind: outcome.kind,
      url: outcome.url,
      status: outcome.status,
      contentType: outcome.contentType,
      bytes: outcome.bytes,
      reason: outcome.reason,
      finalUrl: outcome.finalUrl,
    }));
}

export async function getMirrorArchiveIntegrity(job: MirrorJobRecord) {
  let archiveValid = true;
  try {
    if (job.archiveFile) await validateArchiveFile(job, job.archiveFile);
  } catch (error) {
    archiveValid = false;
    logger.warn({ err: error, jobId: job.id }, "Mirror archive failed integrity validation");
  }
  const manifest = await getMirrorArchiveManifest(job);
  const outcomes = manifest.outcomes;
  const warnings = outcomes
    .filter((outcome) => outcome.status !== "saved")
    .map((outcome) => ({
      kind: outcome.kind,
      url: outcome.url,
      path: outcome.archivePath,
      status: outcome.status,
      reason: outcome.reason,
      httpStatus: outcome.httpStatus,
    }));
  return {
    valid: archiveValid && manifest.schemaVersion === 1 && manifest.jobId === job.id,
    schemaVersion: manifest.schemaVersion,
    fileCount: outcomes.filter((outcome) => outcome.archivePath).length,
    savedCount: outcomes.filter((outcome) => outcome.status === "saved").length,
    warningCount: warnings.length,
    brokenPages: warnings.filter((warning) => warning.kind === "page").length,
    brokenAssets: warnings.filter((warning) => warning.kind === "asset").length,
    warnings,
  };
}

function archiveObjectName(job: MirrorJobRecord): string {
  return `site-mirror/archives/${job.id}.zip`;
}

async function createArchiveFile(job: MirrorJobRecord): Promise<{ file: string; bytes: number }> {
  const file = path.join(tempRoot, `${job.id}.zip`);
  await fs.rm(file, { force: true }).catch(() => undefined);

  await new Promise<void>((resolve, reject) => {
    const output = createWriteStream(file);
    const archive = archiver("zip", { zlib: { level: 9 } });
    let settled = false;
    const fail = (error: unknown) => {
      if (settled) return;
      settled = true;
      reject(error);
    };
    output.once("close", () => {
      if (settled) return;
      settled = true;
      resolve();
    });
    output.once("error", fail);
    archive.once("error", fail);
    archive.pipe(output);
    archive.directory(job.outputDir, false);
    void archive.finalize().catch(fail);
  });

  const stats = await fs.stat(file);
  return { file, bytes: stats.size };
}


async function validateArchiveFile(job: MirrorJobRecord, file: string): Promise<void> {
  const archive = await unzipper.Open.file(file);
  const entries = new Set<string>();
  for (const entry of archive.entries) {
    const normalized = entry.path.replace(/\\/g, "/");
    if (!normalized || normalized.startsWith("/") || normalized.split("/").some((part) => part === "..")) {
      throw new Error("The generated archive contains an unsafe path.");
    }
    entries.add(normalized.replace(/\/$/, ""));
  }
  const manifest = JSON.parse(await fs.readFile(path.join(job.outputDir, "manifest.json"), "utf8")) as MirrorArchiveManifest;
  if (manifest.jobId !== job.id || manifest.schemaVersion !== 1) {
    throw new Error("The generated archive manifest is invalid.");
  }
  for (const outcome of manifest.outcomes) {
    if (!outcome.archivePath) continue;
    const normalized = outcome.archivePath.replace(/\\/g, "/").replace(/^\/+/, "");
    if (!entries.has(normalized)) throw new Error(`Archive validation failed: missing ${normalized}`);
  }
  for (const required of ["manifest.json", "report.json", "README.txt"]) {
    if (!entries.has(required)) throw new Error(`Archive validation failed: missing ${required}`);
  }
}

async function publishArchive(job: MirrorJobRecord): Promise<void> {
  const archive = await createArchiveFile(job);
  await validateArchiveFile(job, archive.file);
  job.archiveFile = archive.file;
  job.archiveBytes = archive.bytes;

  if (useObjectStorage) {
    const objectName = archiveObjectName(job);
    const result = await getObjectStorage().uploadFromFilename(objectName, archive.file, { compress: false });
    if (!result.ok) throw new Error(`Archive storage failed: ${result.error.message}`);
    job.archiveKey = objectName;
  } else {
    job.archiveKey = `local:${archive.file}`;
  }
  await persistImmediately(job);
}

async function streamStoredArchive(
  job: MirrorJobRecord,
  response: NodeJS.WritableStream,
): Promise<void> {
  const source = useObjectStorage && job.archiveKey && !job.archiveKey.startsWith("local:")
    ? getObjectStorage().downloadAsStream(job.archiveKey)
    : createReadStream(job.archiveFile ?? job.archiveKey?.replace(/^local:/, "") ?? "");

  await new Promise<void>((resolve, reject) => {
    source.once("error", reject);
    response.once("error", reject);
    response.once("finish", resolve);
    source.pipe(response);
  });
}

type PreviewZipEntry = NodeJS.ReadableStream & {
  path: string;
  type: string;
  autodrain: () => void;
};

function previewPathIsInsideRoot(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate);
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

function safePreviewEntryPath(root: string, entryPath: string): string {
  const normalized = entryPath.replace(/\\/g, "/");
  if (!normalized || normalized.startsWith("/") || normalized.includes("\0")) {
    throw new Error("The mirror archive contains an invalid preview path.");
  }
  const segments = normalized.split("/");
  if (segments.some((segment) => segment === "..")) {
    throw new Error("The mirror archive contains an unsafe preview path.");
  }
  const candidate = path.resolve(root, ...segments.filter(Boolean));
  if (!previewPathIsInsideRoot(root, candidate)) {
    throw new Error("The mirror archive contains an unsafe preview path.");
  }
  return candidate;
}

async function extractMirrorPreviewArchive(job: MirrorJobRecord): Promise<string> {
  const root = path.resolve(job.outputDir);
  const manifestPath = path.join(root, "manifest.json");
  try {
    await fs.access(manifestPath);
    return root;
  } catch {
    // A completed production job keeps the ZIP in object storage rather than
    // its temporary working directory. Extract it only when preview is first
    // requested, then reuse the job-scoped files for subsequent requests.
  }

  await fs.rm(root, { recursive: true, force: true });
  await fs.mkdir(root, { recursive: true });

  const archiveSource =
    job.archiveFile
      ? createReadStream(job.archiveFile)
      : useObjectStorage && job.archiveKey && !job.archiveKey.startsWith("local:")
        ? getObjectStorage().downloadAsStream(job.archiveKey)
        : null;
  if (!archiveSource) throw new Error("The mirror archive is not available.");

  const parser = unzipper.Parse({ forceStream: true }) as NodeJS.ReadWriteStream & AsyncIterable<PreviewZipEntry>;
  archiveSource.pipe(parser);
  try {
    for await (const entry of parser) {
      const target = safePreviewEntryPath(root, entry.path);
      if (entry.type === "Directory" || entry.path.endsWith("/") || entry.path.endsWith("\\")) {
        entry.autodrain();
        await fs.mkdir(target, { recursive: true });
        continue;
      }
      if (entry.type !== "File") {
        entry.autodrain();
        throw new Error("The mirror archive contains an unsupported preview entry.");
      }
      await fs.mkdir(path.dirname(target), { recursive: true });
      await pipeline(entry, createWriteStream(target));
    }
  } catch (error) {
    await fs.rm(root, { recursive: true, force: true }).catch(() => undefined);
    throw error;
  }
  return root;
}

async function ensureMirrorPreviewFiles(job: MirrorJobRecord): Promise<string> {
  const existing = previewExtractionPromises.get(job.id);
  if (existing) return existing;
  const extraction = extractMirrorPreviewArchive(job).finally(() => {
    previewExtractionPromises.delete(job.id);
  });
  previewExtractionPromises.set(job.id, extraction);
  return extraction;
}

export function getMirrorPreviewStartPath(job: MirrorJobRecord): string | null {
  const startingOutcome = job.outcomes.get(outcomeKey("page", job.url));
  if (startingOutcome?.status === "saved" && startingOutcome.archivePath) {
    return startingOutcome.archivePath.replace(/\\/g, "/");
  }
  const firstSavedPage = [...job.outcomes.values()].find(
    (outcome) => outcome.kind === "page" && outcome.status === "saved" && outcome.archivePath,
  );
  return firstSavedPage?.archivePath?.replace(/\\/g, "/") ?? null;
}

export async function getMirrorPreviewFile(job: MirrorJobRecord, requestedPath: string): Promise<string> {
  const root = await ensureMirrorPreviewFiles(job);
  let decodedPath: string;
  try {
    decodedPath = decodeURIComponent(requestedPath);
  } catch {
    throw new Error("The preview path is invalid.");
  }
  const file = safePreviewEntryPath(root, decodedPath);
  try {
    const stats = await fs.stat(file);
    if (stats.isDirectory()) {
      const indexFile = path.join(file, "index.html");
      if (!previewPathIsInsideRoot(root, indexFile)) throw new Error("The preview path is invalid.");
      return indexFile;
    }
    if (!stats.isFile()) throw new Error("The preview file is not available.");
  } catch (error) {
    if (error instanceof Error && error.message.startsWith("The preview")) throw error;
    throw new Error("The preview file is not available.");
  }
  return file;
}

async function fetchWithValidatedRedirects(
  rawUrl: string,
  origin: URL,
  job: MirrorJobRecord,
): Promise<{ response: Response; finalUrl: URL }> {
  let current = rawUrl;
  for (let redirectCount = 0; redirectCount <= 8; redirectCount += 1) {
    const currentUrl = new URL(current);
    if (!(await isHostnameSafe(currentUrl.hostname))) {
      throw new Error("The response target is not a public address.");
    }

    const response = await fetch(current, {
      signal: AbortSignal.timeout(NAV_TIMEOUT_MS),
      redirect: "manual",
      headers: { "User-Agent": MIRROR_USER_AGENT },
    });
    const location = response.headers.get("location");
    if (location && response.status >= 300 && response.status < 400) {
      const nextUrl = new URL(location, current);
      if (!sameOrigin(nextUrl, origin) || !withinScope(nextUrl, origin, job)) {
        throw new Error("The response redirected outside the allowed crawl scope.");
      }
      job.redirects.set(rawUrl, nextUrl.href);
      current = nextUrl.href;
      continue;
    }

    const finalUrl = new URL(current);
    if (!sameOrigin(finalUrl, origin) || !withinScope(finalUrl, origin, job)) {
      throw new Error("The response ended outside the allowed crawl scope.");
    }
    return { response, finalUrl };
  }
  throw new Error("The response exceeded the redirect limit.");
}

function normalizeResourceValues(values: string[], baseUrl: string): string[] {
  return values
    .map((value) => {
      try {
        const parsed = new URL(value, baseUrl);
        parsed.hash = "";
        return parsed.href;
      } catch {
        return null;
      }
    })
    .filter((value): value is string => Boolean(value));
}

function extractMarkupResources(markup: string): { links: string[]; assets: string[] } {
  const links = new Set<string>();
  const assets = new Set<string>();
  const attributePattern =
    /\b(href|src|poster|data-src)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;
  for (const match of markup.matchAll(attributePattern)) {
    const attribute = match[1]?.toLowerCase();
    const value = match[2] ?? match[3];
    if (!value) continue;
    if (attribute === "href" && /<a\b|<area\b/i.test(markup.slice(Math.max(0, match.index ?? 0) - 32, match.index ?? 0))) {
      links.add(value);
    } else if (attribute === "href" && /(?:^|[^\w])(alternate|canonical|stylesheet|icon)/i.test(markup.slice(Math.max(0, match.index ?? 0) - 120, match.index ?? 0))) {
      assets.add(value);
    } else if (attribute === "href") {
      links.add(value);
    } else {
      assets.add(value);
    }
  }

  const srcsetPattern = /\b(?:srcset)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;
  for (const match of markup.matchAll(srcsetPattern)) {
    for (const candidate of (match[1] ?? match[2] ?? "").split(",")) {
      const url = candidate.trim().split(/\s+/)[0];
      if (url) assets.add(url);
    }
  }
  return { links: [...links], assets: [...assets] };
}

function queueDiscoveredPages(
  job: MirrorJobRecord,
  values: string[],
  baseUrl: string,
  depth: number,
  queue: Array<{ url: string; depth: number }>,
  origin: URL,
  robots: RobotsRules,
): void {
  for (const pageUrl of values) {
    let parsed: URL;
    try {
      parsed = new URL(pageUrl);
    } catch {
      continue;
    }
    if (!withinScope(parsed, origin, job)) continue;
    if (job.discoveredUrls.has(pageUrl)) continue;

    job.discoveredUrls.add(pageUrl);
    job.discoveredDepths.set(pageUrl, depth);
    job.pagesFound = job.discoveredUrls.size;
    if (depth >= job.maxDepth) {
      recordOutcome(job, {
        kind: "page",
        url: pageUrl,
        status: "skipped",
        httpStatus: null,
        contentType: null,
        finalUrl: null,
        archivePath: null,
        reason: "maximum link depth reached",
        attempts: 0,
        bytes: 0,
      });
      continue;
    }
    if (job.discoveredUrls.size > job.maxPages) {
      recordOutcome(job, {
        kind: "page",
        url: pageUrl,
        status: "skipped",
        httpStatus: null,
        contentType: null,
        finalUrl: null,
        archivePath: null,
        reason: "page limit reached",
        attempts: 0,
        bytes: 0,
      });
      continue;
    }
    if (blockedByRobots(parsed, robots)) {
      recordOutcome(job, {
        kind: "page",
        url: pageUrl,
        status: "skipped",
        httpStatus: null,
        contentType: null,
        finalUrl: null,
        archivePath: null,
        reason: "blocked by robots.txt",
        attempts: 0,
        bytes: 0,
      });
      continue;
    }
    if (!job.discoveredUrls.has(pageUrl)) continue;
    queue.push({ url: pageUrl, depth: depth + 1 });
  }
}

async function savePageWithFetchFallback(
  job: MirrorJobRecord,
  current: string,
  depth: number,
  queue: Array<{ url: string; depth: number }>,
  origin: URL,
  robots: RobotsRules,
): Promise<boolean> {
  const { response, finalUrl } = await fetchWithValidatedRedirects(current, origin, job);
  const contentType = response.headers.get("content-type");
  const body = Buffer.from(await response.arrayBuffer());
  const isHtmlDocument = isHtmlResponse(contentType, body);
  const savedContentType =
    isHtmlDocument && !isHtmlContentType(contentType) ? "text/html; charset=utf-8" : contentType;
  if (body.byteLength > job.maxTotalBytes - job.bytesDownloaded) {
    job.sizeLimitReached = true;
    recordOutcome(job, {
      kind: "page",
      url: current,
      status: "skipped",
      httpStatus: response.status,
      contentType: savedContentType,
      finalUrl: finalUrl.href,
      archivePath: null,
      reason: "total byte limit reached",
      attempts: 1,
      bytes: body.byteLength,
    });
    return false;
  }

  if (isHtmlDocument) {
    const markup = body.toString("utf8");
    const resources = extractMarkupResources(markup);
    queueDiscoveredPages(
      job,
      normalizeResourceValues(resources.links, finalUrl.href),
      finalUrl.href,
      depth,
      queue,
      origin,
      robots,
    );
  }
  await writeFileForUrl(job.outputDir, current, body, savedContentType);
  job.savedPages.add(current);
  job.pagesDownloaded += 1;
  job.bytesDownloaded += body.byteLength;
  recordOutcome(job, {
    kind: "page",
    url: current,
    status: "saved",
    httpStatus: response.status,
    contentType: savedContentType,
    finalUrl: finalUrl.href,
    archivePath: filePathForUrl(current, savedContentType),
    reason: null,
    attempts: 1,
    bytes: body.byteLength,
  });
  return true;
}

// A short hash of the query string is appended to the on-disk filename so
// that two URLs which differ only by query (e.g. ?page=1 vs ?page=2) don't
// collide and silently overwrite each other on disk.
function filePathForUrl(rawUrl: string, contentType?: string | null, kind: "page" | "asset" = "page"): string {
  const parsed = new URL(rawUrl);
  const cleanPath = decodeURIComponent(parsed.pathname).replace(/\\/g, "/");
  const safeSegments = cleanPath
    .split("/")
    .filter(Boolean)
    .map((segment) => segment.replace(/[^a-zA-Z0-9._~-]/g, "_"));
  const querySuffix = parsed.search
    ? `~${createHash("sha1").update(parsed.search).digest("hex").slice(0, 8)}`
    : "";
  const contentExtension = extensionForContentType(contentType);

  const last = safeSegments.at(-1) ?? "";
  if (!path.extname(last)) {
    safeSegments.push(`index${querySuffix}${contentExtension ?? ".html"}`);
  } else if (querySuffix) {
    const ext = path.extname(last);
    const base = last.slice(0, -ext.length);
    safeSegments[safeSegments.length - 1] = `${base}${querySuffix}${ext}`;
  } else if (contentExtension && !isHtmlContentType(contentType) && /\.(?:html?|xhtml)$/i.test(last)) {
    const ext = path.extname(last);
    safeSegments[safeSegments.length - 1] = `${last.slice(0, -ext.length)}${contentExtension}`;
  }
  if (safeSegments.length === 0) safeSegments.push(`index${querySuffix}${contentExtension ?? ".html"}`);
  return path.join(kind === "asset" ? "assets" : "pages", parsed.hostname, ...safeSegments);
}

function sameOrigin(candidate: URL, origin: URL): boolean {
  return candidate.origin === origin.origin;
}

function normalizePathPrefix(value: string): string {
  const normalized = value.trim().replace(/\\/g, "/");
  if (!normalized || normalized === "/") return "/";
  return `/${normalized.replace(/^\/+|\/+$/g, "")}`;
}

function pathMatchesPrefix(candidatePath: string, prefix: string): boolean {
  return prefix === "/" || candidatePath === prefix || candidatePath.startsWith(`${prefix}/`);
}

function withinScope(candidate: URL, origin: URL, job: MirrorJobRecord): boolean {
  if (!sameOrigin(candidate, origin)) return false;
  if (!pathMatchesPrefix(candidate.pathname, job.pathPrefix)) return false;
  return !job.excludePaths.some((excluded) => pathMatchesPrefix(candidate.pathname, excluded));
}

function shouldSaveResource(url: URL): boolean {
  return ["http:", "https:"].includes(url.protocol);
}

// --- robots.txt: Disallow/Allow with '*' wildcards and trailing '$'  ------
// anchors, plus Crawl-delay. Still a pragmatic subset of the spec (no
// per-user-agent group precedence beyond "*"), but a real improvement over
// plain prefix matching.

type RobotsRules = {
  rules: Array<{ path: string; allow: boolean }>;
  crawlDelayMs: number | null;
  fetchFailed: boolean;
};

async function loadRobots(origin: URL): Promise<RobotsRules> {
  const rules: Array<{ path: string; allow: boolean }> = [];
  let crawlDelayMs: number | null = null;
  let fetchFailed = false;
  try {
    const robotsUrl = new URL("/robots.txt", origin);
    const response = await fetch(robotsUrl, {
      signal: AbortSignal.timeout(10_000),
      redirect: "manual",
      headers: { "User-Agent": MIRROR_USER_AGENT },
    });
    if (response.status >= 300 && response.status < 400) {
      const location = response.headers.get("location");
      if (location && new URL(location, robotsUrl).origin !== origin.origin) fetchFailed = true;
      else fetchFailed = true;
      return { rules, crawlDelayMs, fetchFailed };
    }
    if (!response.ok) return { rules, crawlDelayMs, fetchFailed: false };
    const body = await response.text();
    let applies = false;
    for (const rawLine of body.split(/\r?\n/)) {
      const [rawKey, ...rawValue] = rawLine.split("#")[0].split(":");
      const key = rawKey?.trim().toLowerCase();
      const value = rawValue.join(":").trim();
      if (key === "user-agent") {
        applies = value === "*" || value === "";
        continue;
      }
      if (!applies) continue;
      if (key === "disallow" && value) rules.push({ path: value, allow: false });
      if (key === "allow" && value) rules.push({ path: value, allow: true });
      if (key === "crawl-delay" && value) {
        const seconds = Number(value);
        if (Number.isFinite(seconds) && seconds >= 0) crawlDelayMs = Math.round(seconds * 1000);
      }
    }
  } catch {
    fetchFailed = true;
  }
  return { rules, crawlDelayMs, fetchFailed };
}

function ruleToRegex(rulePath: string): RegExp {
  const hasEndAnchor = rulePath.endsWith("$");
  const body = hasEndAnchor ? rulePath.slice(0, -1) : rulePath;
  const pattern = body
    .split("*")
    .map((part) => part.replace(/[.+?^${}()|[\]\\]/g, "\\$&"))
    .join(".*");
  return new RegExp(`^${pattern}${hasEndAnchor ? "$" : ""}`);
}

function blockedByRobots(url: URL, robots: RobotsRules): boolean {
  if (robots.rules.length === 0) return false;
  const relativePath = url.pathname + url.search;
  let best: { allow: boolean; specificity: number } | null = null;
  for (const rule of robots.rules) {
    if (!rule.path) continue;
    const regex = ruleToRegex(rule.path);
    if (!regex.test(relativePath) && !regex.test(url.pathname)) continue;
    const specificity = rule.path.length;
    if (!best || specificity > best.specificity) best = { allow: rule.allow, specificity };
  }
  return best ? !best.allow : false;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isRetryableError(error: unknown): boolean {
  const message = error instanceof Error ? error.message.toLowerCase() : String(error).toLowerCase();
  return /timeout|timed out|fetch failed|network|econnreset|econnrefused|socket|temporarily unavailable|503|502|504/.test(message);
}

async function withRetries<T>(operation: (attempt: number) => Promise<T>, maxAttempts = 3): Promise<{ value: T; attempts: number }> {
  let lastError: unknown;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try { return { value: await operation(attempt), attempts: attempt }; }
    catch (error) {
      lastError = error;
      if (attempt >= maxAttempts || !isRetryableError(error)) throw error;
      await sleep(Math.min(4000, 250 * 2 ** (attempt - 1) + Math.floor(Math.random() * 150)));
    }
  }
  throw lastError;
}

async function writeFileForUrl(
  outputDir: string,
  rawUrl: string,
  body: Uint8Array,
  contentType?: string | null,
  kind: "page" | "asset" = "page",
): Promise<void> {
  const target = path.join(outputDir, filePathForUrl(rawUrl, contentType, kind));
  await fs.mkdir(path.dirname(target), { recursive: true });
  await fs.writeFile(target, body);
}

// --- Offline link rewriting -------------------------------------------
//
// Pages are written to disk with their original hrefs during the crawl (a
// page linking to another page that hasn't been visited yet can't be
// rewritten in a single pass). Once the crawl finishes and we know exactly
// which URLs were actually saved, a second pass rewrites href/src/poster
// attributes on every saved page to relative paths that resolve correctly
// inside the downloaded archive. This is what makes the mirror actually
// browsable offline, not just a pile of individually-correct files.
//
// This is attribute-level rewriting via regex, not a full HTML parser —
// it does not rewrite `srcset` lists or URLs inside inline <style> blocks
// or CSS files. Good enough for the common case; a real HTML/CSS parser
// would be the next step if that's ever needed.

const REWRITABLE_ATTR = /\b(href|src|poster)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;

async function rewriteSavedPageFile(
  job: MirrorJobRecord,
  pageUrl: string,
  knownUrls: Set<string>,
): Promise<void> {
  const outcome = job.outcomes.get(outcomeKey("page", pageUrl));
  if (!isHtmlContentType(outcome?.contentType)) return;

  const pageFile = path.join(job.outputDir, filePathForUrl(pageUrl));
  let html: string;
  try {
    html = await fs.readFile(pageFile, "utf8");
  } catch {
    return;
  }

  const resolveLocal = (rawValue: string, sourceUrl: string): string | null => {
    if (!rawValue || /^\s*(#|mailto:|tel:|javascript:|data:|blob:)/i.test(rawValue)) return null;
    let target: URL;
    try {
      target = new URL(rawValue, sourceUrl);
    } catch {
      return null;
    }
    target.hash = "";
    const redirected = job.redirects.get(target.href);
    const canonical = redirected ?? target.href;
    if (!knownUrls.has(target.href) && !knownUrls.has(canonical)) return null;
    const targetOutcome =
      job.outcomes.get(outcomeKey("page", canonical)) ??
      job.outcomes.get(outcomeKey("page", target.href)) ??
      job.outcomes.get(outcomeKey("asset", canonical)) ??
      job.outcomes.get(outcomeKey("asset", target.href));
    if (!targetOutcome?.archivePath) return null;
    const targetFile = path.join(job.outputDir, targetOutcome.archivePath);
    const relative = path.relative(path.dirname(pageFile), targetFile).replace(/\\/g, "/");
    return relative || path.basename(targetFile);
  };

  let rewritten = html.replace(REWRITABLE_ATTR, (match, attr: string, dq?: string, sq?: string) => {
    const rawValue = dq ?? sq;
    if (!rawValue) return match;
    const local = resolveLocal(rawValue, pageUrl);
    if (!local) return match;
    const quote = dq !== undefined ? '"' : "'";
    return `${attr}=${quote}${local}${quote}`;
  });

  // Rewrite responsive image/source sets using the same URL map while keeping descriptors intact.
  rewritten = rewritten.replace(/\bsrcset\s*=\s*(?:"([^"]*)"|'([^']*)')/gi, (match, dq?: string, sq?: string) => {
    const raw = dq ?? sq ?? "";
    const value = raw.split(",").map((candidate: string) => {
      const parts = candidate.trim().split(/\s+/);
      if (!parts[0]) return candidate;
      const local = resolveLocal(parts[0], pageUrl);
      if (local) parts[0] = local;
      return parts.join(" ");
    }).join(", ");
    const quote = dq !== undefined ? '"' : "'";
    return `srcset=${quote}${value}${quote}`;
  });

  if (rewritten !== html) await fs.writeFile(pageFile, rewritten);
}

async function rewriteSavedCssFile(
  job: MirrorJobRecord,
  assetUrl: string,
  knownUrls: Set<string>,
): Promise<void> {
  const outcome = job.outcomes.get(outcomeKey("asset", assetUrl));
  if (!outcome || !/text\/css/i.test(outcome.contentType ?? "") || !outcome.archivePath) return;
  const cssFile = path.join(job.outputDir, outcome.archivePath);
  let css: string;
  try { css = await fs.readFile(cssFile, "utf8"); } catch { return; }
  const rewritten = css.replace(/url\(\s*(["']?)([^)"']+)\1\s*\)/gi, (match, quote: string, raw: string) => {
    const trimmed = raw.trim();
    if (/^(?:data:|blob:|#|https?:\/\/)/i.test(trimmed) && !/^https?:\/\//i.test(trimmed)) return match;
    const local = (() => {
      try {
        const target = new URL(trimmed, assetUrl);
        target.hash = "";
        const canonical = job.redirects.get(target.href) ?? target.href;
        if (!knownUrls.has(target.href) && !knownUrls.has(canonical)) return null;
        const targetOutcome = job.outcomes.get(outcomeKey("asset", canonical)) ?? job.outcomes.get(outcomeKey("asset", target.href));
        if (!targetOutcome?.archivePath) return null;
        return path.relative(path.dirname(cssFile), path.join(job.outputDir, targetOutcome.archivePath)).replace(/\\/g, "/");
      } catch { return null; }
    })();
    return local ? `url(${quote}${local}${quote})` : match;
  });
  if (rewritten !== css) await fs.writeFile(cssFile, rewritten);
}

async function downloadAsset(job: MirrorJobRecord, assetUrl: string, origin: URL): Promise<void> {
  if (job.downloadedAssets.has(assetUrl)) return;
  if (job.bytesDownloaded >= job.maxTotalBytes) {
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "skipped",
      httpStatus: null,
      contentType: null,
      finalUrl: null,
      archivePath: null,
      reason: "total byte limit reached",
      attempts: 0,
      bytes: 0,
    });
    return;
  }

  let attempts = 0;
  const target = new URL(assetUrl);
  if (!(await isHostnameSafe(target.hostname))) {
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "skipped",
      httpStatus: null,
      contentType: null,
      finalUrl: null,
      archivePath: null,
      reason: "target is not a public address",
      attempts,
      bytes: 0,
    });
    return;
  }

  const fetched = await withRetries(() => fetchWithValidatedRedirects(assetUrl, origin, job));
  const { response, finalUrl } = fetched.value;
  attempts = fetched.attempts;
  if (!(await isHostnameSafe(finalUrl.hostname)) || !withinScope(finalUrl, origin, job)) {
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "skipped",
      httpStatus: response.status,
      contentType: response.headers.get("content-type"),
      finalUrl: finalUrl.href,
      archivePath: null,
      reason: "redirected outside the allowed crawl scope",
      attempts,
      bytes: 0,
    });
    return;
  }

  const contentType = response.headers.get("content-type");
  if (!response.ok) {
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "failed",
      httpStatus: response.status,
      contentType,
      finalUrl: finalUrl.href,
      archivePath: null,
      reason: `HTTP ${response.status}`,
      attempts,
      bytes: 0,
    });
    return;
  }

  const declaredLength = Number(response.headers.get("content-length") ?? "0");
  if (declaredLength > job.maxAssetBytes) {
    logger.debug({ assetUrl, declaredLength, jobId: job.id }, "Skipped asset: exceeds per-asset size limit");
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "skipped",
      httpStatus: response.status,
      contentType,
      finalUrl: finalUrl.href,
      archivePath: null,
      reason: "per-asset size limit reached",
      attempts,
      bytes: 0,
    });
    return;
  }

  const body = new Uint8Array(await response.arrayBuffer());
  if (body.byteLength > job.maxAssetBytes) {
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "skipped",
      httpStatus: response.status,
      contentType,
      finalUrl: finalUrl.href,
      archivePath: null,
      reason: "per-asset size limit reached",
      attempts,
      bytes: body.byteLength,
    });
    return;
  }
  if (job.bytesDownloaded + body.byteLength > job.maxTotalBytes) {
    job.sizeLimitReached = true;
    recordOutcome(job, {
      kind: "asset",
      url: assetUrl,
      status: "skipped",
      httpStatus: response.status,
      contentType,
      finalUrl: finalUrl.href,
      archivePath: null,
      reason: "total byte limit reached",
      attempts,
      bytes: body.byteLength,
    });
    return;
  }

  await writeFileForUrl(job.outputDir, assetUrl, body, contentType, "asset");
  job.downloadedAssets.add(assetUrl);
  job.assetsDownloaded += 1;
  job.bytesDownloaded += body.byteLength;
  recordOutcome(job, {
    kind: "asset",
    url: assetUrl,
    status: "saved",
    httpStatus: response.status,
    contentType,
    finalUrl: finalUrl.href,
    archivePath: filePathForUrl(assetUrl, contentType, "asset"),
    reason: null,
    attempts,
    bytes: body.byteLength,
  });
}

async function runWithConcurrency<T>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<void>,
): Promise<void> {
  if (items.length === 0) return;
  let cursor = 0;
  const runnerCount = Math.max(1, Math.min(limit, items.length));
  await Promise.all(
    Array.from({ length: runnerCount }, async () => {
      while (cursor < items.length) {
        const item = items[cursor++];
        await worker(item);
      }
    }),
  );
}

// Re-validates every request the page makes (not just the initial
// navigation) against the same private-address rules, closing the
// time-of-check/time-of-use gap a DNS-rebinding attack would exploit.
// Also skips resource types we don't need for a DOM-only crawl.
async function configureRequestInterception(page: Page, job: MirrorJobRecord): Promise<void> {
  await page.setRequestInterception(true);
  page.on("request", (req: HTTPRequest) => {
    void (async () => {
      try {
        if (BLOCKED_RESOURCE_TYPES.has(req.resourceType())) {
          await req.abort("blockedbyclient");
          return;
        }

        let target: URL;
        try {
          target = new URL(req.url());
        } catch {
          await req.abort("blockedbyclient");
          return;
        }

        if (["data:", "blob:", "about:"].includes(target.protocol)) {
          await req.continue();
          return;
        }
        if (!["http:", "https:"].includes(target.protocol)) {
          await req.abort("blockedbyclient");
          return;
        }
        if (!(await isHostnameSafe(target.hostname))) {
          logger.warn({ url: target.href, jobId: job.id }, "Blocked request to a local or private address");
          await req.abort("blockedbyclient");
          return;
        }
        await req.continue();
      } catch {
        await req.abort("blockedbyclient").catch(() => undefined);
      }
    })();
  });
}

async function runJob(job: MirrorJobRecord): Promise<void> {
  job.progressPhase = "discovering";
  job.message = "Checking URL safety.";
  const origin = await assertSafePublicUrl(job.url);
  job.message = "Checking robots.txt.";
  const robots = job.respectRobotsTxt ? await loadRobots(origin) : { rules: [], crawlDelayMs: null, fetchFailed: false };
  if (robots.fetchFailed) emitEvent(job, "policy", "robots.txt could not be fetched; crawl continued with that policy decision visible.", origin.href);
  const effectiveDelayMs = Math.min(Math.max(job.requestDelayMs, robots.crawlDelayMs ?? 0), 30_000);
  job.message = "Preparing browser.";
  const executablePath = await ensureBrowserAvailable();

  const queue: Array<{ url: string; depth: number }> = [];
  const queuedUrls = new Set<string>();
  const seen = new Set<string>();
  if (job.discoveredUrls.size === 0) {
    job.discoveredUrls.add(origin.href);
    job.discoveredDepths.set(origin.href, 0);
  }
  for (const discoveredUrl of job.discoveredUrls) {
    const outcome = job.outcomes.get(outcomeKey("page", discoveredUrl));
    if (outcome?.status === "saved") {
      seen.add(discoveredUrl);
      continue;
    }
    if (outcome?.status === "skipped" && /(?:maximum link depth|page limit|robots\.txt)/i.test(outcome.reason ?? "")) {
      seen.add(discoveredUrl);
      continue;
    }
    const depth = job.discoveredDepths.get(discoveredUrl) ?? 0;
    queue.push({ url: discoveredUrl, depth });
    queuedUrls.add(discoveredUrl);
  }
  if (queue.length === 0 && !seen.has(origin.href)) {
    queue.push({ url: origin.href, depth: job.discoveredDepths.get(origin.href) ?? 0 });
    queuedUrls.add(origin.href);
  }
  job.pagesFound = job.discoveredUrls.size;
  emitEvent(job, "crawl", "Crawl worker started or resumed.", job.url);
  job.message = "Launching browser.";
  const browser = await puppeteer.launch({
    executablePath,
    headless: true,
    args: [
      "--no-sandbox",
      "--disable-setuid-sandbox",
      "--disable-dev-shm-usage",
      "--disable-gpu",
      "--disable-software-rasterizer",
      "--disable-background-networking",
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
      "--disable-features=Translate,BackForwardCache",
      "--no-zygote",
      "--single-process",
    ],
    timeout: 30_000,
  });
  job.browser = browser;
  const page = await browser.newPage();
  page.setDefaultNavigationTimeout(NAV_TIMEOUT_MS);
  await configureRequestInterception(page, job);
  job.message = "Opening the starting page.";

  try {
    while (queue.length > 0 && seen.size < job.maxPages) {
      if (job.cancelRequested) {
        job.status = "cancelled";
        job.message = "Mirror cancelled.";
        return;
      }
      if (job.startedAt && Date.now() - job.startedAt.getTime() > job.timeoutMs) {
        job.timedOut = true;
        break;
      }
      if (job.bytesDownloaded >= job.maxTotalBytes) {
        job.sizeLimitReached = true;
        break;
      }

      const queueEntry = queue.shift()!;
      const current = queueEntry.url;
      if (seen.has(current)) continue;
      const currentUrl = new URL(current);
      if (!withinScope(currentUrl, origin, job) || blockedByRobots(currentUrl, robots)) {
        recordOutcome(job, {
          kind: "page",
          url: current,
          status: "skipped",
          httpStatus: null,
          contentType: null,
          finalUrl: null,
          archivePath: null,
          reason: "outside the allowed scope or blocked by robots.txt",
          attempts: 0,
          bytes: 0,
        });
        continue;
      }
      seen.add(current);
      job.progressPhase = "saving";
      job.pagesFound = job.discoveredUrls.size;
      job.currentUrl = current;
      emitEvent(job, "request", "Fetching page.", current);

      try {
        const response = await page.goto(current, { waitUntil: "domcontentloaded" });
        if (!response) {
          throw new Error("The page did not return an HTTP response.");
        }

        // A same-origin URL can still redirect off-origin server-side;
        // re-check scope against where we actually landed.
        const finalUrl = new URL(response.url());
        const contentType = response.headers()["content-type"] ?? null;
        if (!sameOrigin(finalUrl, origin) || !withinScope(finalUrl, origin, job)) {
          logger.debug({ from: current, to: finalUrl.href, jobId: job.id }, "Skipped page: redirected outside scope");
          recordOutcome(job, {
            kind: "page",
            url: current,
            status: "skipped",
            httpStatus: response.status(),
            contentType,
            finalUrl: finalUrl.href,
            archivePath: null,
            reason: "redirected outside the allowed crawl scope",
            attempts: 1,
            bytes: 0,
          });
          continue;
        }
        if (finalUrl.href !== current) job.redirects.set(current, finalUrl.href);

        const renderedContentType = await page
          .evaluate(
            () =>
              (globalThis as unknown as { document?: { contentType?: string } }).document?.contentType ?? null,
          )
          .catch(() => null);
        const isHtmlDocument = isHtmlContentType(contentType) || isHtmlContentType(renderedContentType);
        const savedContentType = isHtmlDocument
          ? isHtmlContentType(contentType)
            ? contentType
            : "text/html; charset=utf-8"
          : contentType ?? renderedContentType;

        if (effectiveDelayMs > 0) await sleep(effectiveDelayMs);

        const resources = isHtmlDocument
          ? await page.evaluate(() => {
          const links = new Set<string>();
          const assets = new Set<string>();
          const pageDocument = (
            globalThis as unknown as {
              document: {
                querySelectorAll: (
                  selector: string,
                ) => {
                  forEach: (
                    callback: (element: {
                      getAttribute: (name: string) => string | null;
                    }) => void,
                  ) => void;
                };
              };
            }
          ).document;
          const linkElements = pageDocument.querySelectorAll("a[href]");
          linkElements.forEach((element) => {
            const value = element.getAttribute("href");
            if (value) links.add(value);
          });
          const assetElements = pageDocument.querySelectorAll(
            "link[href], img[src], script[src], source[src], video[src], audio[src], iframe[src]",
          );
          assetElements.forEach((element) => {
            const value =
              element.getAttribute("href") ??
              element.getAttribute("src") ??
              element.getAttribute("data-src");
            if (value) assets.add(value);
          });
          const srcsetElements = pageDocument.querySelectorAll("img[srcset], source[srcset]");
          srcsetElements.forEach((element) => {
            const value = element.getAttribute("srcset");
            if (!value) return;
            for (const candidate of value.split(",")) {
              const url = candidate.trim().split(/\s+/)[0];
              if (url) assets.add(url);
            }
          });
          return { links: [...links], assets: [...assets] };
            })
          : { links: [], assets: [] };
        const normalizeResources = (values: string[]) =>
          values
            .map((value) => {
              try {
                const parsed = new URL(value, current);
                parsed.hash = "";
                return parsed.href;
              } catch {
                return null;
              }
            })
            .filter((value): value is string => Boolean(value));

        const normalizedLinks = normalizeResources(resources.links);
        const normalizedAssets = normalizeResources(resources.assets);
        const internalPages = normalizedLinks.filter((value) => {
          try {
            return withinScope(new URL(value), origin, job);
          } catch {
            return false;
          }
        });
        for (const pageUrl of internalPages) {
          if (job.discoveredUrls.has(pageUrl)) continue;
          job.discoveredUrls.add(pageUrl);
          job.discoveredDepths.set(pageUrl, queueEntry.depth + 1);
          job.pagesFound = job.discoveredUrls.size;

          if (queueEntry.depth >= job.maxDepth) {
            recordOutcome(job, {
              kind: "page",
              url: pageUrl,
              status: "skipped",
              httpStatus: null,
              contentType: null,
              finalUrl: null,
              archivePath: null,
              reason: "maximum link depth reached",
              attempts: 0,
              bytes: 0,
            });
            continue;
          }
          if (job.discoveredUrls.size > job.maxPages) {
            recordOutcome(job, {
              kind: "page",
              url: pageUrl,
              status: "skipped",
              httpStatus: null,
              contentType: null,
              finalUrl: null,
              archivePath: null,
              reason: "page limit reached",
              attempts: 0,
              bytes: 0,
            });
            continue;
          }
          if (!seen.has(pageUrl) && !queuedUrls.has(pageUrl)) {
            queue.push({ url: pageUrl, depth: queueEntry.depth + 1 });
            queuedUrls.add(pageUrl);
          }
        }

        const assetUrls = job.includeAssets
          ? normalizedAssets.filter((value) => {
              try {
                const parsed = new URL(value);
                return withinScope(parsed, origin, job) && shouldSaveResource(parsed);
              } catch {
                return false;
              }
            })
          : [];
        job.progressPhase = "downloading_assets";
        await runWithConcurrency(assetUrls, ASSET_DOWNLOAD_CONCURRENCY, async (assetUrl) => {
          if (job.cancelRequested || job.bytesDownloaded >= job.maxTotalBytes) return;
          try {
            await downloadAsset(job, assetUrl, origin);
          } catch (error) {
            recordOutcome(job, {
              kind: "asset",
              url: assetUrl,
              status: "failed",
              httpStatus: null,
              contentType: null,
              finalUrl: null,
              archivePath: null,
              reason: error instanceof Error ? error.message : "asset request failed",
              attempts: 1,
              bytes: 0,
            });
            logger.debug({ err: error, assetUrl, jobId: job.id }, "Asset download failed; continuing");
          }
        });

        let bodyContentType: string | null = savedContentType;
        let bodyFinalUrl = finalUrl;
        let bodyStatus = response.status();
        let body: Buffer;
        if (isHtmlDocument) {
          body = Buffer.from(await page.content());
        } else {
          // Chromium can replace downloads such as PDFs with an internal
          // viewer document. Fetch the original response through the
          // validated direct pipeline so the archive contains the source
          // bytes, not the browser viewer's HTML.
          const directResponse = await fetchWithValidatedRedirects(current, origin, job);
          bodyContentType = directResponse.response.headers.get("content-type");
          bodyFinalUrl = directResponse.finalUrl;
          bodyStatus = directResponse.response.status;
          body = Buffer.from(await directResponse.response.arrayBuffer());
          if (isHtmlResponse(bodyContentType, body)) {
            bodyContentType =
              isHtmlContentType(bodyContentType) ? bodyContentType : "text/html; charset=utf-8";
            const directMarkup = body.toString("utf8");
            const directResources = extractMarkupResources(directMarkup);
            queueDiscoveredPages(
              job,
              normalizeResourceValues(directResources.links, bodyFinalUrl.href),
              bodyFinalUrl.href,
              queueEntry.depth,
              queue,
              origin,
              robots,
            );
          }
        }
        if (job.bytesDownloaded + body.byteLength > job.maxTotalBytes) {
          job.sizeLimitReached = true;
          recordOutcome(job, {
            kind: "page",
            url: current,
            status: "skipped",
            httpStatus: bodyStatus,
            contentType: bodyContentType,
            finalUrl: bodyFinalUrl.href,
            archivePath: null,
            reason: "total byte limit reached",
            attempts: 1,
            bytes: body.byteLength,
          });
          continue;
        }
        await writeFileForUrl(job.outputDir, current, body, bodyContentType);
        job.savedPages.add(current);
        job.pagesDownloaded += 1;
        job.bytesDownloaded += body.byteLength;
        recordOutcome(job, {
          kind: "page",
          url: current,
          status: "saved",
          httpStatus: bodyStatus,
          contentType: bodyContentType,
          finalUrl: bodyFinalUrl.href,
          archivePath: filePathForUrl(current, bodyContentType),
          reason: null,
          attempts: 1,
          bytes: body.byteLength,
        });
      } catch (error) {
        // A browser navigation can fail even when the origin can return a
        // usable document. Fall back to a validated direct response before
        // marking the page as failed.
        try {
          await withRetries(() => savePageWithFetchFallback(job, current, queueEntry.depth, queue, origin, robots));
        } catch (fallbackError) {
          recordOutcome(job, {
            kind: "page",
            url: current,
            status: "failed",
            httpStatus: null,
            contentType: null,
            finalUrl: null,
            archivePath: null,
            reason:
              fallbackError instanceof Error
                ? fallbackError.message
                : error instanceof Error
                  ? error.message
                  : "page request failed",
            attempts: 2,
            bytes: 0,
          });
        }
        logger.debug({ err: error, url: current, jobId: job.id }, "Failed to crawl page; continuing");
      }
    }

    if (job.status !== "cancelled") {
      job.progressPhase = "rewriting";
      const knownUrls = new Set<string>([...job.savedPages, ...job.downloadedAssets]);
      for (const pageUrl of job.savedPages) {
        if (job.cancelRequested) break;
        await rewriteSavedPageFile(job, pageUrl, knownUrls).catch((error) => {
          logger.debug({ err: error, pageUrl, jobId: job.id }, "Failed to rewrite links for a saved page");
        });
      }
      for (const assetUrl of job.downloadedAssets) {
        if (job.cancelRequested) break;
        await rewriteSavedCssFile(job, assetUrl, knownUrls).catch((error) => {
          logger.debug({ err: error, assetUrl, jobId: job.id }, "Failed to rewrite CSS asset links");
        });
      }

      job.progressPhase = "packaging";
      const hasWarnings =
        job.pagesSkipped > 0 ||
        job.pagesFailed > 0 ||
        job.assetsSkipped > 0 ||
        job.assetsFailed > 0 ||
        job.timedOut ||
        job.sizeLimitReached;
      job.status = hasWarnings ? "completed_with_warnings" : "completed";
      const reasons: string[] = [];
      if (job.timedOut) reasons.push("time limit reached");
      if (job.sizeLimitReached) reasons.push("size limit reached");
      if (job.pagesFailed || job.assetsFailed) reasons.push(`${job.pagesFailed + job.assetsFailed} request failures`);
      if (job.pagesSkipped || job.assetsSkipped) reasons.push(`${job.pagesSkipped + job.assetsSkipped} skipped`);
      const suffix = reasons.length ? ` (stopped early: ${reasons.join(", ")})` : "";
      emitEvent(job, "complete", "Crawl finished; sealing archive.");
      job.message = `Saved ${job.pagesDownloaded} page${job.pagesDownloaded === 1 ? "" : "s"} and ${job.assetsDownloaded} asset${job.assetsDownloaded === 1 ? "" : "s"}.${suffix}`;
      await writeArchiveReports(job);
      try {
        await publishArchive(job);
      } catch (error) {
        job.archiveStorageFailed = true;
        job.status = "completed_with_warnings";
        job.message += " Archive storage is temporarily unavailable.";
        logger.warn({ err: error, jobId: job.id }, "Failed to publish mirror archive");
        await persistImmediately(job);
      }
    }
  } finally {
    job.currentUrl = null;
    job.completedAt = new Date().toISOString();
    job.browser = null;
    await browser.close().catch(() => undefined);
    await persistImmediately(job).catch((error) => {
      logger.warn({ err: error, jobId: job.id }, "Failed to persist final mirror job state");
    });
  }
}

// --- Scheduling: a bounded number of jobs run concurrently; the rest wait
// their turn. Without this, N simultaneous mirror requests would each
// launch their own Chromium instance and could exhaust server resources.

let activeJobCount = 0;
const pendingJobIds: string[] = [];

function maybeStartNext(): void {
  while (activeJobCount < MAX_CONCURRENT_JOBS && pendingJobIds.length > 0) {
    const nextId = pendingJobIds.shift()!;
    const job = jobs.get(nextId);
    if (!job || job.cancelRequested) continue;
    activeJobCount += 1;
    void runJobLifecycle(job).finally(() => {
      activeJobCount -= 1;
      maybeStartNext();
    });
  }
}

function hydrateMirrorJob(
  row: Awaited<ReturnType<typeof listPersistedMirrorJobs>>[number],
): MirrorJobRecord {
  const config = row.config as MirrorJobConfigSnapshot;
  const progress = row.progress as MirrorJobProgressSnapshot;
  const completedAt = row.completedAt?.toISOString() ?? null;
  return {
    id: row.id,
    url: row.url,
    status: row.status as MirrorStatus,
    pagesFound: progress.pagesFound,
    pagesDownloaded: progress.pagesDownloaded,
    pagesSkipped: progress.pagesSkipped,
    pagesFailed: progress.pagesFailed,
    assetsDownloaded: progress.assetsDownloaded,
    assetsSkipped: progress.assetsSkipped,
    assetsFailed: progress.assetsFailed,
    bytesDownloaded: progress.bytesDownloaded,
    maxPages: config.maxPages,
    requestDelayMs: config.requestDelayMs,
    respectRobotsTxt: config.respectRobotsTxt,
    maxDepth: config.maxDepth,
    includeAssets: config.includeAssets,
    pathPrefix: config.pathPrefix,
    excludePaths: config.excludePaths,
    timeoutMs: config.timeoutMs,
    maxTotalBytes: config.maxTotalBytes,
    maxAssetBytes: config.maxAssetBytes,
    currentUrl: progress.currentUrl,
    progressPhase: progress.progressPhase,
    message: progress.message,
    createdAt: row.createdAt,
    startedAt: row.startedAt,
    completedAt,
    outputDir: path.join(tempRoot, row.id),
    archiveKey: row.archiveKey,
    archiveBytes: row.archiveBytes,
    archiveFile: row.archiveKey?.startsWith("local:") ? row.archiveKey.slice("local:".length) : null,
    archiveStorageFailed: !row.archiveKey && Boolean(completedAt),
    cancelRequested: false,
    browser: null,
    downloadedAssets: new Set(progress.downloadedAssets),
    savedPages: new Set(progress.savedPages),
    outcomes: new Map(progress.outcomes.map((outcome) => [outcomeKey(outcome.kind, outcome.url), outcome])),
    discoveredUrls: new Set(progress.discoveredUrls),
    redirects: new Map(progress.redirects),
    discoveredDepths: new Map(progress.discoveredDepths ?? []),
    events: progress.events ?? [],
    timedOut: progress.timedOut,
    sizeLimitReached: progress.sizeLimitReached,
  };
}

export async function initializeMirrorJobs(): Promise<void> {
  try {
    const rows = await listPersistedMirrorJobs(100);
    for (const row of rows) {
      const job = hydrateMirrorJob(row);
      if (job.status === "queued" || job.status === "running") {
        await fs.rm(job.outputDir, { recursive: true, force: true }).catch(() => undefined);
        await fs.mkdir(job.outputDir, { recursive: true });
        job.status = "queued";
        job.startedAt = null;
        job.completedAt = null;
        job.currentUrl = null;
        job.progressPhase = "queued";
        job.message = "Recovered after a server restart; saved outcomes are preserved.";
        job.cancelRequested = false;
        job.archiveKey = null;
        job.archiveBytes = null;
        job.archiveFile = null;
        job.archiveStorageFailed = false;
        job.timedOut = false;
        job.sizeLimitReached = false;
        emitEvent(job, "recovery", "Recovered after a server restart; resuming unfinished work.");
        jobs.set(job.id, job);
        pendingJobIds.push(job.id);
        await persistImmediately(job);
      } else {
        jobs.set(job.id, job);
      }
    }
    maybeStartNext();
  } catch (error) {
    logger.warn({ err: error }, "Mirror history could not be restored; continuing with in-memory jobs");
  }
}

async function runJobLifecycle(job: MirrorJobRecord): Promise<void> {
  if (job.cancelRequested) {
    job.status = "cancelled";
    job.message = "Cancelled before it started.";
    job.completedAt = new Date().toISOString();
    await persistImmediately(job).catch(() => undefined);
    return;
  }
  job.status = "running";
  job.startedAt = new Date();
  job.message = "Crawling same-origin pages and assets.";
  await persistImmediately(job).catch((error) => {
    logger.warn({ err: error, jobId: job.id }, "Failed to persist mirror job start");
  });
  try {
    await runJob(job);
  } catch (error) {
    job.status = job.cancelRequested ? "cancelled" : "failed";
    job.message = error instanceof Error ? error.message : "Mirror failed.";
    job.completedAt = new Date().toISOString();
    logger.warn({ err: error, jobId: job.id }, "Mirror job failed");
    if (job.browser) {
      await job.browser.close().catch(() => undefined);
      job.browser = null;
    }
    await persistImmediately(job).catch((persistError) => {
      logger.warn({ err: persistError, jobId: job.id }, "Failed to persist failed mirror job");
    });
  }
}

function scheduleJob(id: string): void {
  pendingJobIds.push(id);
  maybeStartNext();
}

// --- Retention sweep: finished jobs (and their temp directories) are kept
// in memory only for a bounded window, so a long-running server doesn't
// leak memory or disk across many mirror jobs.

let cleanupTimer: NodeJS.Timeout | null = null;

async function sweepFinishedJobs(): Promise<void> {
  const now = Date.now();
  for (const [id, job] of jobs) {
    const isFinished =
      job.status === "completed" ||
      job.status === "completed_with_warnings" ||
      job.status === "failed" ||
      job.status === "cancelled";
    if (!isFinished || !job.completedAt) continue;
    if (now - new Date(job.completedAt).getTime() < JOB_RETENTION_MS) continue;
    await fs.rm(job.outputDir, { recursive: true, force: true }).catch(() => undefined);
    await fs.rm(job.archiveFile ?? "", { force: true }).catch(() => undefined);
    if (useObjectStorage && job.archiveKey && !job.archiveKey.startsWith("local:")) {
      await getObjectStorage().delete(job.archiveKey, { ignoreNotFound: true }).catch(() => undefined);
    }
    await deletePersistedMirrorJob(id).catch(() => undefined);
    jobs.delete(id);
  }
}

function scheduleCleanupSweep(): void {
  if (cleanupTimer) return;
  const intervalMs = Math.min(JOB_RETENTION_MS, 30 * 60 * 1000);
  cleanupTimer = setInterval(() => {
    void sweepFinishedJobs();
  }, intervalMs);
  cleanupTimer.unref?.();
}

scheduleCleanupSweep();

export async function createMirrorJob(input: {
  url: string;
  maxPages?: number;
  requestDelayMs?: number;
  respectRobotsTxt?: boolean;
  maxDepth?: number;
  includeAssets?: boolean;
  pathPrefix?: string;
  excludePaths?: string[];
  timeoutMs?: number;
  maxTotalBytes?: number;
}): Promise<MirrorJobRecord> {
  const safeUrl = await assertSafePublicUrl(input.url);
  const id = randomUUID();
  const outputDir = path.join(tempRoot, id);
  await fs.mkdir(outputDir, { recursive: true });
  const job: MirrorJobRecord = {
    id,
    url: safeUrl.href,
    status: "queued",
    pagesFound: 0,
    pagesDownloaded: 0,
    pagesSkipped: 0,
    pagesFailed: 0,
    assetsDownloaded: 0,
    assetsSkipped: 0,
    assetsFailed: 0,
    bytesDownloaded: 0,
    maxPages: input.maxPages ?? 100,
    requestDelayMs: input.requestDelayMs ?? 250,
    respectRobotsTxt: input.respectRobotsTxt ?? true,
    maxDepth: input.maxDepth ?? 3,
    includeAssets: input.includeAssets ?? true,
    pathPrefix: normalizePathPrefix(input.pathPrefix ?? "/"),
    excludePaths: (input.excludePaths ?? []).map(normalizePathPrefix),
    timeoutMs: clamp(input.timeoutMs ?? DEFAULT_JOB_TIMEOUT_MS, MIN_JOB_TIMEOUT_MS, MAX_JOB_TIMEOUT_MS),
    maxTotalBytes: clamp(input.maxTotalBytes ?? DEFAULT_MAX_TOTAL_BYTES, MIN_TOTAL_BYTES, HARD_MAX_TOTAL_BYTES),
    maxAssetBytes: MAX_ASSET_BYTES,
    currentUrl: null,
    progressPhase: "queued",
    message: "Waiting to start.",
    createdAt: new Date(),
    startedAt: null,
    completedAt: null,
    outputDir,
    archiveKey: null,
    archiveBytes: null,
    archiveFile: null,
    archiveStorageFailed: false,
    cancelRequested: false,
    browser: null,
    downloadedAssets: new Set<string>(),
    savedPages: new Set<string>(),
    outcomes: new Map<string, MirrorOutcome>(),
    discoveredUrls: new Set<string>(),
    redirects: new Map<string, string>(),
    discoveredDepths: new Map<string, number>(),
    events: [],
    timedOut: false,
    sizeLimitReached: false,
  };
  await persistImmediately(job);
  jobs.set(id, job);
  scheduleJob(id);
  return job;
}

function comparableMirrorUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    parsed.hash = "";
    return parsed.href;
  } catch {
    return rawUrl.trim();
  }
}

export function findActiveMirrorJob(url: string): MirrorJobRecord | undefined {
  const comparable = comparableMirrorUrl(url);
  return [...jobs.values()].find(
    (job) =>
      (job.status === "queued" || job.status === "running") &&
      comparableMirrorUrl(job.url) === comparable,
  );
}

export function findRecentEquivalentMirrorJob(url: string, windowMs = 15 * 60 * 1000): MirrorJobRecord | undefined {
  const comparable = comparableMirrorUrl(url);
  const cutoff = Date.now() - windowMs;
  return [...jobs.values()].find((job) => {
    const terminal = job.status === "completed" || job.status === "completed_with_warnings" || job.status === "failed" || job.status === "cancelled";
    return terminal && job.createdAt.getTime() >= cutoff && comparableMirrorUrl(job.url) === comparable;
  });
}

export async function retryMirrorJob(id: string): Promise<MirrorJobRecord | undefined> {
  const source = jobs.get(id);
  if (!source) return undefined;
  if (source.status === "queued" || source.status === "running") return source;
  return createMirrorJob({
    url: source.url,
    maxPages: source.maxPages,
    requestDelayMs: source.requestDelayMs,
    respectRobotsTxt: source.respectRobotsTxt,
    maxDepth: source.maxDepth,
    includeAssets: source.includeAssets,
    pathPrefix: source.pathPrefix,
    excludePaths: source.excludePaths,
    timeoutMs: source.timeoutMs,
    maxTotalBytes: source.maxTotalBytes,
  });
}

export async function resumeMirrorJob(id: string): Promise<MirrorJobRecord | undefined> {
  const job = jobs.get(id);
  if (!job) return undefined;
  if (job.status === "queued" || job.status === "running") return job;
  if (job.status === "completed" || job.status === "completed_with_warnings") return job;
  job.status = "queued";
  job.startedAt = null;
  job.completedAt = null;
  job.cancelRequested = false;
  job.archiveKey = null;
  job.archiveBytes = null;
  job.archiveFile = null;
  job.archiveStorageFailed = false;
  job.timedOut = false;
  job.sizeLimitReached = false;
  job.progressPhase = "queued";
  job.message = "Resuming unfinished work from the last durable checkpoint.";
  emitEvent(job, "resume", "Resuming unfinished work from the last durable checkpoint.");
  await persistImmediately(job);
  scheduleJob(job.id);
  return job;
}

export function getMirrorJob(id: string): MirrorJobRecord | undefined {
  return jobs.get(id);
}

export function listMirrorJobs(limit = 20): MirrorJobRecord[] {
  const capped = clamp(Math.trunc(limit), 1, 100);
  return [...jobs.values()]
    .sort((a, b) => b.createdAt.getTime() - a.createdAt.getTime())
    .slice(0, capped);
}

export async function cancelMirrorJob(id: string): Promise<MirrorJobRecord | undefined> {
  const job = jobs.get(id);
  if (!job) return undefined;
  if (job.status === "queued" || job.status === "running") {
    job.cancelRequested = true;
    job.message = "Cancellation requested.";
    const pendingIndex = pendingJobIds.indexOf(id);
    if (pendingIndex !== -1) {
      pendingJobIds.splice(pendingIndex, 1);
      job.status = "cancelled";
      job.message = "Cancelled before it started.";
      job.completedAt = new Date().toISOString();
    }
    await job.browser?.close().catch(() => undefined);
    await persistImmediately(job).catch((error) => {
      logger.warn({ err: error, jobId: job.id }, "Failed to persist mirror cancellation");
    });
  }
  return job;
}

export function getPublicMirrorJob(job: MirrorJobRecord) {
  return publicJob(job);
}

export async function streamMirrorZip(job: MirrorJobRecord, response: NodeJS.WritableStream) {
  if (!job.archiveKey) {
    if (!job.outputDir) throw new Error("The mirror archive is not available.");
    await publishArchive(job);
  }
  await streamStoredArchive(job, response);
}

// Called on process shutdown so in-flight Chromium instances don't linger.
export async function shutdownMirrorJobs(): Promise<void> {
  if (cleanupTimer) {
    clearInterval(cleanupTimer);
    cleanupTimer = null;
  }
  await Promise.all([...jobs.values()].map((job) => job.browser?.close().catch(() => undefined)));
}
