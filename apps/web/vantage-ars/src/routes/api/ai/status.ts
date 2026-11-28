import { createFileRoute } from "@tanstack/react-router";
import { resolveModelTarget } from "@/lib/office/ai-provider";

/**
 * Public AI-staff readiness probe. Reports provider/model and credential
 * presence only — never values, endpoint URLs, or secret material.
 */
export const Route = createFileRoute("/api/ai/status")({
  server: {
    handlers: {
      GET: async () => {
        const target = resolveModelTarget(process.env);
        return Response.json({
          ok: true,
          provider: target?.provider ?? "none",
          model: target?.model ?? null,
          workersAi: {
            accountId: Boolean(process.env.CLOUDFLARE_ACCOUNT_ID?.trim()),
            apiToken: Boolean(process.env.CLOUDFLARE_API_TOKEN?.trim()),
          },
          xai: Boolean(process.env.XAI_API_KEY?.trim()),
          openrouter: Boolean(process.env.OPENROUTER_API_KEY?.trim()),
          note: target
            ? "AI staff can call the configured reasoning model."
            : "AI staff will report unavailable until a supported provider is configured on the host.",
        });
      },
    },
  },
} as any);
