export type JobView = {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  stage: string;
  /** Every pipeline stage: waiting, running, done or failed. Stages that do not need each other run together. */
  stages: Record<string, string>;
  progress: number;
  /** Why a stage failed or a model call was refused, in the provider's own words. */
  warnings: string[];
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
    warnings: Array.isArray(job.warnings) ? job.warnings.map(String) : [],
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

/** One place of the review limit: the video it was taken for, when (milliseconds), and the heartbeat of the
 *  review record that was in storage at that moment (null: there was none). Older places have no `seen`. */
export type Place = { id: string; at: number; seen?: number | null };

/** Reads the stored places. The older record, a plain list of ids with no time, is still understood. */
export function readPlaces(data: unknown): Place[] {
  const d = (data ?? {}) as { places?: unknown; ids?: unknown };
  const out: Place[] = [];
  if (Array.isArray(d.places)) {
    for (const p of d.places as { id?: unknown; at?: unknown; seen?: unknown }[]) {
      if (p && typeof p.id === "string") out.push({ id: p.id, at: Number(p.at) || 0, seen: typeof p.seen === "number" ? p.seen : null });
    }
  } else if (Array.isArray(d.ids)) {
    for (const id of d.ids) if (typeof id === "string") out.push({ id, at: 0 });
  }
  return out;
}

/**
 * What a place counts as. A finished review keeps its place for good. A review that is waiting or running
 * holds it for as long as it lasts. A failed one gives it back, so a failure never uses up the limit.
 */
export function placeState(place: Place, job: any | null, nowMs: number, staleMs = 180_000): "done" | "running" | "free" {
  if (job?.status === "done") return "done";
  // No record yet, or still the one that was there when the place was taken (a failed video started again):
  // the review was asked for a moment ago and its record is about to be written.
  const unwritten = !job || (typeof place.seen === "number" && Number(job.heartbeat) === place.seen);
  if (unwritten) return nowMs - place.at < staleMs ? "running" : "free";
  return jobView(job, nowMs, staleMs).status === "failed" ? "free" : "running";
}

const LIMIT_KEY = "limits/reviews.json";

/** The places taken so far, each with what it counts as now. Deleting the object in R2 resets the count. */
async function readJob(bucket: R2Bucket, id: string): Promise<any | null> {
  const object = await bucket.get(`jobs/${id}/job.json`);
  return object ? await object.json() : null;
}

async function placesNow(bucket: R2Bucket, nowMs: number) {
  const object = await bucket.get(LIMIT_KEY);
  const places = readPlaces(object ? await object.json() : null);
  const states = await Promise.all(places.map(async (p) => placeState(p, await readJob(bucket, p.id), nowMs)));
  return { etag: object?.etag ?? null, places, states };
}

/** How many places count: finished reviews, and reviews that are waiting or running. Failed ones do not. */
export async function placesUsed(bucket: R2Bucket, nowMs: number): Promise<{ used: number; running: number }> {
  const { states } = await placesNow(bucket, nowMs);
  const running = states.filter((s) => s === "running").length;
  return { used: running + states.filter((s) => s === "done").length, running };
}

/**
 * Takes a place for a review that is about to start. False when every place is held. The write only goes
 * through if nobody changed the record since it was read, so two visitors cannot take the last place together.
 */
export async function takePlace(bucket: R2Bucket, id: string, max: number, now: () => number): Promise<boolean> {
  const json = { httpMetadata: { contentType: "application/json" } };
  const before = await readJob(bucket, id);
  const seen = typeof before?.heartbeat === "number" ? before.heartbeat : null;
  for (let attempt = 0; attempt < 6; attempt++) {
    const at = now();
    const { etag, places, states } = await placesNow(bucket, at);
    // Places of failed reviews are dropped here. The video's own earlier place is replaced, never counted twice.
    const kept = places.filter((p, i) => p.id !== id && states[i] !== "free");
    if (kept.length >= max) return false;
    const body = JSON.stringify({ places: [...kept, { id, at, seen }] });
    const stored = etag ? await bucket.put(LIMIT_KEY, body, { ...json, onlyIf: { etagMatches: etag } })
      : await bucket.put(LIMIT_KEY, body, json);
    if (stored) return true;
  }
  throw new Error("The review limit record kept changing.");
}

/** Gives back the place a video holds, if it holds one: a review started again on the visitor's own keys uses none. */
export async function leavePlace(bucket: R2Bucket, id: string): Promise<void> {
  for (let attempt = 0; attempt < 6; attempt++) {
    const object = await bucket.get(LIMIT_KEY);
    const places = readPlaces(object ? await object.json() : null);
    if (!object || !places.some((p) => p.id === id)) return;
    const body = JSON.stringify({ places: places.filter((p) => p.id !== id) });
    const stored = await bucket.put(LIMIT_KEY, body, { httpMetadata: { contentType: "application/json" }, onlyIf: { etagMatches: object.etag } });
    if (stored) return;
  }
}

/** What a video may be for a review on the site's own keys. Longer or larger videos need the visitor's keys. */
export type FreeLimits = { seconds: number; megabytes: number; bytes: number };

/** Reads the two settings. A missing or broken one falls back to 100 seconds and 100 MB. */
export function freeLimits(seconds: string | undefined, megabytes: string | undefined): FreeLimits {
  const positive = (text: string | undefined, fallback: number) => {
    const n = Number(text);
    return text !== undefined && text.trim() !== "" && Number.isFinite(n) && n > 0 ? n : fallback;
  };
  const mb = positive(megabytes, 100);
  return { seconds: positive(seconds, 100), megabytes: mb, bytes: Math.floor(mb * 1024 * 1024) };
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

/**
 * The secret that signs sessions: a random value of its own, joined with the site's user name and password.
 * The random part means a guessed password cannot be tried out by forging a cookie, so the sign-in form is
 * the only place a password can be tested. The other two mean changing the password signs everybody out.
 * With any of the three missing, or a random part too short to be one, the result is empty and nobody gets in.
 */
export function signingSecret(random: string | undefined, user: string | undefined, password: string | undefined): string {
  if (!random || random.length < 32 || !user || !password) return "";
  return `${random}\n${user}\n${password}`;
}

/** A session is "<expiry in seconds>.<signature>", so nothing has to be stored for it. */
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

/** Wrong sign-ins in a row an address gets. The one that reaches this number blocks the address. */
export const LOGIN_TRIES = 3;

/** What is remembered about one address: its wrong sign-ins in a row, and when it was blocked (milliseconds). */
export type GuardState = { fails: number; blockedAt: number | null };

/** What the sign-in form is told. `until` is when a block ends (milliseconds); null with `blocked` means no end. */
export type GuardAnswer = { allowed: boolean; blocked: boolean; left: number; until: number | null };

/** How long a block lasts, in milliseconds, from the LOGIN_BLOCK_HOURS setting. 0 means until it is lifted by hand. */
export function blockLength(setting: string | undefined): number {
  const hours = setting === undefined || setting.trim() === "" ? 24 : Number(setting);
  return Number.isFinite(hours) && hours >= 0 ? Math.round(hours * 3600_000) : 24 * 3600_000;
}

function guardAnswer(state: GuardState | null, allowed: boolean, blockMs: number, tries: number): GuardAnswer {
  const blocked = !!state && state.blockedAt !== null;
  return { allowed, blocked, left: blocked ? 0 : Math.max(0, tries - (state?.fails ?? 0)),
    until: blocked && blockMs > 0 ? state!.blockedAt! + blockMs : null };
}

/** The state as it counts now: a block that has run its time is forgotten together with its wrong tries. */
function guardCurrent(state: GuardState | null, nowMs: number, blockMs: number): GuardState | null {
  if (!state || state.blockedAt === null) return state;
  return blockMs > 0 && nowMs >= state.blockedAt + blockMs ? null : state;
}

/** What an address would be told right now, without counting anything. */
export function guardLook(state: GuardState | null, nowMs: number, blockMs: number, tries = LOGIN_TRIES): GuardAnswer {
  return guardAnswer(guardCurrent(state, nowMs, blockMs), false, blockMs, tries);
}

/**
 * Counts one sign-in try. `ok` says whether the user name and password were right.
 * A blocked address gets nothing, not even with the right password, so a block cannot be guessed through.
 * A right sign-in forgets the wrong tries before it. The wrong try that uses up the last one blocks the address.
 */
export function guardStep(state: GuardState | null, ok: boolean, nowMs: number, blockMs: number,
                          tries = LOGIN_TRIES): { state: GuardState | null; answer: GuardAnswer } {
  const current = guardCurrent(state, nowMs, blockMs);
  if (current && current.blockedAt !== null) return { state: current, answer: guardAnswer(current, false, blockMs, tries) };
  if (ok) return { state: null, answer: guardAnswer(null, true, blockMs, tries) };
  const fails = (current?.fails ?? 0) + 1;
  const next: GuardState = { fails, blockedAt: fails >= tries ? nowMs : null };
  return { state: next, answer: guardAnswer(next, false, blockMs, tries) };
}

/**
 * The name wrong sign-ins are counted under. An IPv4 address counts as itself. An IPv6 address counts as its
 * first 64 bits, because one connection usually owns that whole range and could otherwise use a new address
 * for every try. A request with no address at all shares one name with every other such request.
 */
export function addressKey(ip: string | null | undefined): string {
  const text = (ip ?? "").trim().toLowerCase();
  if (!text) return "unknown";
  if (!text.includes(":")) return text;
  const mapped = /^::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/.exec(text);
  if (mapped) return mapped[1];
  const [head, tail] = text.split("::") as [string, string | undefined];
  const first = head ? head.split(":") : [];
  const last = tail ? tail.split(":") : [];
  const groups = tail === undefined ? first : [...first, ...Array(Math.max(0, 8 - first.length - last.length)).fill("0"), ...last];
  return groups.slice(0, 4).map((g) => g.replace(/^0+(?=.)/, "")).join(":") + "::/64";
}

/** The sentence shown with a wrong or refused sign-in. */
export function guardMessage(answer: GuardAnswer, blockMs: number): string {
  if (answer.blocked) {
    const hours = blockMs / 3600_000;
    const length = blockMs === 0 ? "until the site owner lifts the block"
      : `for ${hours === 1 ? "1 hour" : `${Number(hours.toFixed(1))} hours`}`;
    return `Too many wrong sign-ins. This network address is blocked ${length}.`;
  }
  return `Wrong user name or password. ${answer.left === 1 ? "1 try" : `${answer.left} tries`} left before this network address is blocked.`;
}
