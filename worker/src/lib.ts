export type JobView = {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  stage: string;
  /** Every pipeline stage: waiting, running, done or failed. Stages that do not need each other run together. */
  stages: Record<string, string>;
  progress: number;
  review: unknown | null;
  error: string | null;
};

/** What the page is shown. A job whose heartbeat went stale is reported failed so it never hangs on "running". */
export function jobView(job: any, nowMs: number, staleMs = 180_000): JobView {
  const view: JobView = {
    id: String(job.id),
    status: job.status,
    stage: job.stage ?? "",
    stages: job.stages ?? {},
    progress: Number(job.progress ?? 0),
    review: job.review ?? null,
    error: job.error ?? null,
  };
  const active = view.status === "queued" || view.status === "running";
  if (active && nowMs - Number(job.heartbeat ?? 0) * 1000 > staleMs) {
    view.status = "failed";
    view.error = "The review worker restarted. Please run it again.";
  }
  return view;
}

/** Parses a single-range header. Returns null for "send the whole object". */
export function parseRange(header: string | null, size: number): { offset: number; length: number } | null {
  const m = /^bytes=(\d*)-(\d*)$/.exec(header ?? "");
  if (!m || (m[1] === "" && m[2] === "")) return null;
  if (m[1] === "") {
    const suffix = Math.min(Number(m[2]), size);
    return suffix > 0 ? { offset: size - suffix, length: suffix } : null;
  }
  const start = Number(m[1]);
  if (start >= size) return null;
  const end = m[2] === "" ? size - 1 : Math.min(Number(m[2]), size - 1);
  if (end < start) return null;
  return { offset: start, length: end - start + 1 };
}

function sameText(a: string, b: string): boolean {
  // Compares every character whatever the result, so the time taken does not reveal how much matched.
  let diff = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return diff === 0;
}

/** Checks an "Authorization: Basic ..." header. With no password configured nobody gets in. */
export function authorized(header: string | null, user: string | undefined, password: string | undefined): boolean {
  if (!user || !password) return false;
  const m = /^Basic\s+([A-Za-z0-9+/=]+)$/i.exec(header ?? "");
  if (!m) return false;
  let decoded: string;
  try {
    decoded = atob(m[1]);
  } catch {
    return false;
  }
  const at = decoded.indexOf(":");
  if (at < 0) return false;
  const okUser = sameText(decoded.slice(0, at), user);
  const okPassword = sameText(decoded.slice(at + 1), password);
  return okUser && okPassword;
}

/** Reasoning level per model step that every reported result was measured with. Mirrors app/config.py. */
export const EFFORT_LEVELS = ["low", "medium", "high"] as const;
export const TESTED_EFFORTS: Record<string, string> = {
  episode_map: "medium", factsheets: "low", scene_critic: "medium", first_viewer: "low",
  consistency: "medium", defects: "low", lipsync: "low", verify_frames: "medium",
  verify_clip: "medium", filter: "low", wording: "low",
};

/**
 * Checks reasoning levels sent by the page. A step may be raised above its tested level, never lowered, and
 * nothing but a known step and level is accepted. Returns only the raised steps, or a message to show.
 */
export function raisedEfforts(input: unknown): { efforts: Record<string, string> } | { error: string } {
  if (input === undefined || input === null) return { efforts: {} };
  if (typeof input !== "object" || Array.isArray(input)) return { error: "Bad reasoning settings." };
  const efforts: Record<string, string> = {};
  for (const [step, level] of Object.entries(input as Record<string, unknown>)) {
    const tested = Object.hasOwn(TESTED_EFFORTS, step) ? TESTED_EFFORTS[step] : undefined;
    if (tested === undefined) return { error: `Unknown step: ${step}.` };
    const at = EFFORT_LEVELS.indexOf(level as (typeof EFFORT_LEVELS)[number]);
    if (at < 0) return { error: `Unknown reasoning level for ${step}.` };
    if (at < EFFORT_LEVELS.indexOf(tested as (typeof EFFORT_LEVELS)[number])) {
      return { error: `${step} cannot run below the tested level (${tested}).` };
    }
    if (level !== tested) efforts[step] = level as string;
  }
  return { efforts };
}

/** Checks a user name and password without revealing by timing how much of either matched. */
export function credentialsMatch(user: unknown, password: unknown, wantUser: string | undefined,
                                 wantPassword: string | undefined): boolean {
  if (!wantUser || !wantPassword || typeof user !== "string" || typeof password !== "string") return false;
  const okUser = sameText(user, wantUser);
  const okPassword = sameText(password, wantPassword);
  return okUser && okPassword;
}

export const SESSION_COOKIE = "er_session";
export const SESSION_SECONDS = 7 * 24 * 3600;

async function hmacHex(secret: string, message: string): Promise<string> {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(message)));
  return [...sig].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** A session is "<expiry in seconds>.<signature>". The signing secret is the site's own user name and password,
 *  so nothing extra has to be stored and changing the password signs everybody out. */
export async function newSession(secret: string, nowMs: number, seconds = SESSION_SECONDS): Promise<string> {
  const expiry = Math.floor(nowMs / 1000) + seconds;
  return `${expiry}.${await hmacHex(secret, `session:${expiry}`)}`;
}

export async function sessionValid(cookieHeader: string | null, secret: string, nowMs: number): Promise<boolean> {
  if (!secret) return false;
  for (const part of (cookieHeader ?? "").split(";")) {
    const at = part.indexOf("=");
    if (at < 0 || part.slice(0, at).trim() !== SESSION_COOKIE) continue;
    const m = /^(\d{1,12})\.([0-9a-f]{64})$/.exec(part.slice(at + 1).trim());
    if (!m || Number(m[1]) * 1000 <= nowMs) return false;
    return sameText(m[2], await hmacHex(secret, `session:${m[1]}`));
  }
  return false;
}
