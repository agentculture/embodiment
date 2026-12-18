// api/contextStrip.ts
//
// `GET /api/context/points` (embodiment/http/server.py, D5 t20; the switch is t23's): the
// context's points for the still strip, behind the page's guard. The answer is the payload
// itself (`state`, `current`, `version`, `dimensions`, `points: [{order, size, vector}]`, ...),
// never text. With `EMBODIMENT_CONTEXT_STRIP` off it is `state: "off"` with no points.
import { readPoints, type StripPoints } from "../strip/stripSet";

export const CONTEXT_POINTS_PATH = "/api/context/points";

export interface ContextPointsOptions {
  fetchFn?: typeof fetch;
}

/** One read of the points; null when the route did not answer a points payload (an error,
 *  a refusal, a network failure). Never throws. */
export async function fetchContextPoints(
  secret: string,
  options: ContextPointsOptions = {},
): Promise<StripPoints | null> {
  const headers: Record<string, string> = {};
  if (secret) headers.Authorization = `Bearer ${secret}`;
  try {
    const response = await (options.fetchFn ?? fetch)(CONTEXT_POINTS_PATH, { headers });
    if (!response.ok) return null;
    return readPoints(await response.json());
  } catch {
    return null;
  }
}
