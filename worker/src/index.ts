import { AwsClient } from "aws4fetch";
import type { LoginGuard } from "./guard";
import { addressKey, blockLength, credentialsMatch, freeLimits, guardMessage, jobView, leavePlace, LOGIN_TRIES, newSession,
  parseRange, placesUsed, raisedEfforts, SESSION_COOKIE, SESSION_SECONDS, sessionValid, signingSecret, takePlace, type GuardAnswer } from "./lib";

export { LoginGuard } from "./guard";
export { ReviewRunner } from "./runner";

export interface Env {
  BUCKET: R2Bucket;
  RUNNER: DurableObjectNamespace;
  GUARD: DurableObjectNamespace<LoginGuard>;
  ASSETS: Fetcher;
  R2_ACCOUNT_ID: string;
  R2_ACCESS_KEY_ID: string;
  R2_SECRET_ACCESS_KEY: string;
  R2_BUCKET_NAME: string;
  BACKEND: string;
  DEFECT_STRATEGY: string;
  LIPSYNC_STRATEGY: string;
  /** Which description of the reviewer the pipeline works from. Optional: without it the measured one applies. */
  REVIEWER_PROFILE?: string;
  /** Model calls each provider gets at one time. Optional: without them the pipeline's own defaults apply. */
  GOOGLE_CONCURRENCY?: string;
  OPENROUTER_CONCURRENCY?: string;
  /** Reviews the container works on at one time. Optional: without it the container's own default applies. */
  PARALLEL_REVIEWS?: string;
  KEEP_WARM: string;
  AUTH_USER: string;
  AUTH_PASSWORD: string;
  /** A random value that signs sessions. Without it (at least 32 characters) nobody gets in. */
  SESSION_SECRET: string;
  /** Hours an address stays blocked after three wrong sign-ins. "0" means until the block is lifted by hand. */
  LOGIN_BLOCK_HOURS?: string;
  /** Part of the name wrong sign-ins are counted under. Changing it lifts every block and forgets every wrong try. */
  LOGIN_BLOCKS_VERSION?: string;
  /** How many reviews the site's own keys pay for. Reviews on a visitor's keys are not counted. */
  MAX_REVIEWS: string;
  /** What a video may be for a review on the site's own keys. Optional: 100 seconds and 100 MB without them. */
  FREE_MAX_SECONDS?: string;
  FREE_MAX_MB?: string;
  /** The site's own model keys (secrets). Optional: with them the first reviews of short videos need no keys, and
   *  a visitor's own keys are for everything beyond that. Without them every review needs the visitor's keys. */
  OPENROUTER_API_KEY?: string;
  GEMINI_API_KEY?: string;
}

const MAX_UPLOAD_BYTES = 150 * 1024 * 1024;
const ID = /^[0-9a-f-]{8,64}$/;

const limitMessage = (max: number) =>
  `The ${max} ${max === 1 ? "review" : "reviews"} on this site's keys are used. Enter your own API keys to run more.`;

const JSON_TYPE = { httpMetadata: { contentType: "application/json" } };

async function readJob(env: Env, id: string): Promise<any | null> {
  const object = await env.BUCKET.get(`jobs/${id}/job.json`);
  return object ? await object.json() : null;
}

const maxReviews = (env: Env) => {
  const n = Number(env.MAX_REVIEWS);
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : 0; // a missing or broken setting accepts nothing
};

type KeyState = { ok: boolean | null; message: string };
type KeyCheck = { openrouter: KeyState; gemini: KeyState };

/** Asks each provider whether the visitor's key works. Both checks are free and nothing is stored.
 *  `ok: null` means not checked (no key given, or the provider could not be reached). */
async function checkKeys(openrouterKey: string, geminiKey: string): Promise<KeyCheck> {
  const out: KeyCheck = { openrouter: { ok: null, message: "" }, gemini: { ok: null, message: "" } };
  if (openrouterKey) {
    try {
      const r = await fetch("https://openrouter.ai/api/v1/key", { headers: { Authorization: `Bearer ${openrouterKey}` } });
      if (r.status === 401 || r.status === 403) {
        await r.body?.cancel();
        out.openrouter = { ok: false, message: "OpenRouter did not accept that API key." };
      } else if (r.ok) {
        const data = ((await r.json()) as { data?: { limit_remaining?: unknown } }).data;
        const left = typeof data?.limit_remaining === "number" ? data.limit_remaining : null;
        out.openrouter = left !== null && left <= 0
          ? { ok: false, message: "OpenRouter accepted the key, but its spending limit is used up ($0.00 left). Raise the limit or use another key." }
          : { ok: true, message: left === null ? "Key accepted." : `Key accepted. Spending limit left on this key: $${left.toFixed(2)}.` };
      } else {
        await r.body?.cancel();
        out.openrouter.message = "OpenRouter could not be reached to check the key.";
      }
    } catch {
      out.openrouter.message = "OpenRouter could not be reached to check the key."; // the review itself will report it
    }
  }
  if (geminiKey) {
    try {
      const r = await fetch("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1",
        { headers: { "x-goog-api-key": geminiKey } });
      await r.body?.cancel();
      if (r.status === 400 || r.status === 401 || r.status === 403) {
        out.gemini = { ok: false, message: "Google did not accept that Gemini API key." };
      } else if (r.ok) {
        out.gemini = { ok: true, message: "Key accepted." };
      } else {
        out.gemini.message = "Google could not be reached to check the key.";
      }
    } catch {
      out.gemini.message = "Google could not be reached to check the key.";
    }
  }
  return out;
}

/** A message when a key was refused, or null if nothing stands in the way of a review. */
async function keyProblem(openrouterKey: string, geminiKey: string): Promise<string | null> {
  const check = await checkKeys(openrouterKey, geminiKey);
  if (check.openrouter.ok === false) return check.openrouter.message;
  if (check.gemini.ok === false) return check.gemini.message;
  return null;
}

const sessionCookie = (value: string, maxAge: number) =>
  `${SESSION_COOKIE}=${value}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`;

const json = (body: unknown, status = 200) => Response.json(body, { status });
const NO_STORE = { "Cache-Control": "no-store" };

/** The object that counts the wrong sign-ins of the address this request comes from. Cloudflare sets the header
 *  itself, so a visitor cannot choose the address they are counted under. */
const guard = (env: Env, request: Request) => env.GUARD.get(env.GUARD.idFromName(
  `${env.LOGIN_BLOCKS_VERSION ?? ""}|${addressKey(request.headers.get("cf-connecting-ip"))}`));

/** What the sign-in page is told about this address. */
const guardView = (answer: GuardAnswer, env: Env) => ({
  blocked: answer.blocked, left: answer.left, until: answer.until, tries: LOGIN_TRIES,
  blockHours: blockLength(env.LOGIN_BLOCK_HOURS) / 3600_000,
});

/** A page of the site, never kept by the browser: after signing out, "Back" asks again and is sent to sign in. */
async function page(env: Env, request: Request): Promise<Response> {
  const response = await env.ASSETS.fetch(request);
  if (!(response.headers.get("content-type") ?? "").includes("text/html")) return response;
  const headers = new Headers(response.headers);
  headers.set("Cache-Control", "no-store");
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}
const runner = (env: Env) => env.RUNNER.get(env.RUNNER.idFromName("main"));

async function presignedUpload(env: Env, id: string): Promise<string> {
  const client = new AwsClient({
    accessKeyId: env.R2_ACCESS_KEY_ID,
    secretAccessKey: env.R2_SECRET_ACCESS_KEY,
    service: "s3",
    region: "auto",
  });
  const url = `https://${env.R2_ACCOUNT_ID}.r2.cloudflarestorage.com/${env.R2_BUCKET_NAME}/uploads/${id}/source?X-Amz-Expires=3600`;
  const signed = await client.sign(new Request(url, { method: "PUT" }), { aws: { signQuery: true } });
  return signed.url;
}

async function serveObject(env: Env, key: string, contentType: string, request: Request): Promise<Response> {
  const head = await env.BUCKET.head(key);
  if (!head) return json({ error: "Not found." }, 404);
  const range = parseRange(request.headers.get("range"), head.size);
  const headers = new Headers({ "Content-Type": contentType, "Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600" });
  if (range) {
    const object = await env.BUCKET.get(key, { range });
    if (!object) return json({ error: "Not found." }, 404);
    headers.set("Content-Range", `bytes ${range.offset}-${range.offset + range.length - 1}/${head.size}`);
    headers.set("Content-Length", String(range.length));
    return new Response(object.body, { status: 206, headers });
  }
  const object = await env.BUCKET.get(key);
  if (!object) return json({ error: "Not found." }, 404);
  headers.set("Content-Length", String(head.size));
  return new Response(object.body, { headers });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const path = url.pathname;
    // Empty when the session secret or the site's sign-in details are missing: then nobody gets in.
    const secret = signingSecret(env.SESSION_SECRET, env.AUTH_USER, env.AUTH_PASSWORD);
    if (path === "/api/login") {
      // The sign-in form is the only place a password is ever checked. Every try is counted for the address it
      // comes from, whatever user name it names, and a blocked address is refused before anything else.
      if (!secret) return Response.json({ error: "Sign-in is not set up on this site." }, { status: 503, headers: NO_STORE });
      try {
        if (request.method === "GET") return Response.json(guardView(await guard(env, request).look(), env), { headers: NO_STORE });
        if (request.method !== "POST") return Response.json({ error: "Not found." }, { status: 404, headers: NO_STORE });
        let body: { user?: unknown; password?: unknown } = {};
        try { body = (await request.json()) as typeof body; } catch { /* counted as a wrong try */ }
        const trimmed = (value: unknown) => (typeof value === "string" ? value.trim() : value);
        const ok = credentialsMatch(trimmed(body.user), trimmed(body.password), env.AUTH_USER, env.AUTH_PASSWORD);
        const answer = await guard(env, request).record(ok);
        if (answer.allowed) {
          return Response.json({ ok: true }, { headers: {
            "Set-Cookie": sessionCookie(await newSession(secret, Date.now()), SESSION_SECONDS), ...NO_STORE } });
        }
        await scheduler.wait(500);
        return Response.json({ error: guardMessage(answer, blockLength(env.LOGIN_BLOCK_HOURS)), ...guardView(answer, env) },
          { status: answer.blocked ? 429 : 401, headers: NO_STORE });
      } catch (error) {
        console.error(error); // the count could not be read or written: nobody is let in on an uncounted try
        return Response.json({ error: "Sign-in is not available right now. Please try again in a minute." },
          { status: 503, headers: NO_STORE });
      }
    }
    if (path === "/api/logout" && request.method === "POST") {
      return Response.json({ ok: true }, { headers: { "Set-Cookie": sessionCookie("", 0), ...NO_STORE } });
    }
    const signedIn = await sessionValid(request.headers.get("cookie"), secret, Date.now());
    if (path === "/login") {
      if (signedIn) return new Response(null, { status: 302, headers: { Location: "/", "Cache-Control": "no-store" } });
      return page(env, request);
    }
    if (!signedIn) {
      if (path.startsWith("/api/")) {
        return Response.json({ error: "Sign in first." }, { status: 401, headers: { "Cache-Control": "no-store" } });
      }
      return new Response(null, { status: 302, headers: { Location: "/login", "Cache-Control": "no-store" } });
    }
    try {
      if (path === "/api/limit" && request.method === "GET") {
        const { used, running } = await placesUsed(env.BUCKET, Date.now()), max = maxReviews(env);
        // used, max, left: the reviews the site's own keys pay for. free: what a video may be for one of them.
        const free = freeLimits(env.FREE_MAX_SECONDS, env.FREE_MAX_MB);
        return json({ used, running, max, left: Math.max(0, max - used), keysRequired: !env.OPENROUTER_API_KEY,
          free: { seconds: free.seconds, megabytes: free.megabytes, bytes: free.bytes }, signOut: true });
      }
      if (path === "/api/keys/check" && request.method === "POST") {
        const body = (await request.json()) as { openrouterKey?: string; geminiKey?: string };
        const openrouterKey = String(body.openrouterKey ?? "").trim(), geminiKey = String(body.geminiKey ?? "").trim();
        if (openrouterKey.length > 300 || geminiKey.length > 300) return json({ error: "That key is too long." }, 400);
        return json(await checkKeys(openrouterKey, geminiKey));
      }
      if (path === "/api/examples" && request.method === "GET") {
        const object = await env.BUCKET.get("examples/index.json");
        return json(object ? await object.json() : { examples: [] });
      }
      const ex = /^\/api\/examples\/([a-z0-9-]{1,40})(\/video|\/evidence\/([\w.-]+\.jpg))?$/.exec(path);
      if (ex && request.method === "GET") {
        if (ex[2] === "/video") return serveObject(env, `examples/${ex[1]}/video.mp4`, "video/mp4", request);
        if (ex[3]) return serveObject(env, `examples/${ex[1]}/evidence/${ex[3]}`, "image/jpeg", request);
        const object = await env.BUCKET.get(`examples/${ex[1]}/review.json`);
        if (!object) return json({ error: "Not found." }, 404);
        return json(await object.json());
      }
      if (path === "/api/uploads" && request.method === "POST") {
        // Whether a review may run is decided when it is started: only then is it known whose keys pay for it.
        const id = crypto.randomUUID();
        return json({ id, uploadUrl: await presignedUpload(env, id) });
      }
      if (path === "/api/reviews" && request.method === "POST") {
        const body = (await request.json()) as { id?: string; openrouterKey?: string; geminiKey?: string; efforts?: unknown;
          cap?: unknown };
        const openrouterKey = (body.openrouterKey ?? "").trim();
        const geminiKey = (body.geminiKey ?? "").trim();
        const id = body.id ?? "";
        if (!ID.test(id)) return json({ error: "Bad id." }, 400);
        // The models are fixed. Only the reasoning level of a step can be chosen, and only upwards.
        const levels = raisedEfforts(body.efforts);
        if ("error" in levels) return json({ error: levels.error }, 400);
        const head = await env.BUCKET.head(`uploads/${id}/source`);
        if (!head) return json({ error: "Upload not found." }, 400);
        if (head.size > MAX_UPLOAD_BYTES) return json({ error: "The file is larger than 150 MB." }, 413);
        const existing = await readJob(env, id);
        // A finished review is only opened again. One that is waiting or running is left alone: asking twice
        // must not put its record back to "waiting". Anything else (new, or failed) is started.
        const state = existing ? jobView(existing, Date.now()).status : "failed";
        if (state === "failed") {
          // A visitor's own keys are passed on in memory and never written anywhere. With no OpenRouter key from
          // the visitor the review runs on the site's keys, if it has any: those pay for a few reviews of short videos.
          const free = freeLimits(env.FREE_MAX_SECONDS, env.FREE_MAX_MB);
          if (!openrouterKey && !env.OPENROUTER_API_KEY) return json({ error: "Enter your OpenRouter API key to run a review." }, 400);
          if (openrouterKey.length > 300 || geminiKey.length > 300) return json({ error: "That key is too long." }, 400);
          if (openrouterKey) {
            const problem = await keyProblem(openrouterKey, geminiKey);
            if (problem) return json({ error: problem }, 400);
            await leavePlace(env.BUCKET, id);  // this video may have failed earlier on the site's keys
          } else {
            if (head.size > free.bytes) {
              return json({ error: `The file is larger than ${free.megabytes} MB, the most this site's keys cover. `
                + "Enter your own API keys to review it.", needKeys: true }, 413);
            }
            if (!(await takePlace(env.BUCKET, id, maxReviews(env), Date.now))) {
              return json({ error: limitMessage(maxReviews(env)), needKeys: true }, 403);
            }
          }
          const record = (status: string, error: string | null) => env.BUCKET.put(`jobs/${id}/job.json`, JSON.stringify({
            id, status, stage: "", progress: 0, heartbeat: Date.now() / 1000, review: null, error }), JSON_TYPE);
          await record("queued", null);
          let started = false;
          try {
            const r = await runner(env).fetch("http://runner/jobs", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              // On the site's keys a review covers the start of a video. A longer one is cut to that if the
              // visitor agreed (cap), and refused by the container otherwise: only it can measure the length.
              body: JSON.stringify({ id, mode: "best", openrouter_key: openrouterKey, gemini_key: geminiKey,
                efforts: levels.efforts,
                ...(openrouterKey ? {} : { free_seconds: free.seconds, cut: body.cap === true }) }),
            });
            started = r.ok;
          } catch (error) {
            console.error(error);
          }
          if (!started) {
            // Recorded as failed, so the place this review took is given back at once.
            const message = "The review worker could not start. Please try again.";
            await record("failed", message);
            return json({ error: message }, 503);
          }
        }
        return json({ id });
      }
      const m = /^\/api\/reviews\/([0-9a-f-]{8,64})(\/video|\/evidence\/([\w.-]+\.jpg))?$/.exec(path);
      if (m && request.method === "GET") {
        const id = m[1];
        if (m[2] === "/video") return serveObject(env, `jobs/${id}/proxy.mp4`, "video/mp4", request);
        if (m[3]) return serveObject(env, `jobs/${id}/evidence/${m[3]}`, "image/jpeg", request);
        const job = await readJob(env, id);
        if (!job) return json({ error: "Not found." }, 404);
        return json(jobView(job, Date.now()));
      }
      if (path.startsWith("/api/")) return json({ error: "Not found." }, 404);
      return page(env, request);
    } catch (error) {
      console.error(error);
      return json({ error: "Something went wrong. Please try again." }, 500);
    }
  },

  async scheduled(_controller: ScheduledController, env: Env): Promise<void> {
    if (env.KEEP_WARM === "1") {
      await runner(env).fetch("http://runner/health");
    }
  },
} satisfies ExportedHandler<Env>;
