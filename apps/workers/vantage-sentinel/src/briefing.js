/**
 * Normalise the /api/briefing response at the dashboard boundary.
 *
 * The API returns an envelope ({ ok, briefing }); older direct-record callers
 * remain supported. Invalid, null, and error-only envelopes produce no record.
 */
export function unwrapBriefingResponse(response) {
  if (!response || typeof response !== "object" || Array.isArray(response)) {
    return null;
  }

  if (Object.prototype.hasOwnProperty.call(response, "briefing")) {
    const briefing = response.briefing;
    return briefing && typeof briefing === "object" && !Array.isArray(briefing)
      ? briefing
      : null;
  }

  if (typeof response.text === "string" && typeof response.status === "string") {
    return response;
  }

  return null;
}
