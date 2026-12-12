import { AwsClient } from "aws4fetch";
import { authorized, credentialsMatch, jobView, newSession, parseRange, raisedEfforts, SESSION_COOKIE, SESSION_SECONDS,
  sessionValid } from "./lib";

export { ReviewRunner } from "./runner";

export interface Env {
  BUCKET: R2Bucket;
  RUNNER: DurableObjectNamespace;
  ASSETS: Fetcher;
  R2_ACCOUNT_ID: string;
  R2_ACCESS_KEY_ID: string;
  R2_SECRET_ACCESS_KEY: string;
  R2_BUCKET_NAME: string;
  BACKEND: string;
  DEFECT_STRATEGY: string;
  LIPSYNC_STRATEGY: string;
  /** Model calls each provider gets at one time. Optional: without them the pipeline's own defaults apply. */
  GOOGLE_CONCURRENCY?: string;
  OPENROUTER_CONCURRENCY?: string;
  KEEP_WARM: string;
  AUTH_USER: string;
  AUTH_PASSWORD: string;
  MAX_REVIEWS: string;
}

const MAX_UPLOAD_BYTES = 150 * 1024 * 1024;
const ID = /^[0-9a-f-]{8,64}$/;

const LIMIT_KEY = "limits/reviews.json";
const LIMIT_MESSAGE = "This demo has reached its limit of reviewed videos.";

/** Ids of every video a review was started for. Deleting the object in R2 resets the count. */
async function startedIds(env: Env): Promise<string[]> {
  const object = await env.BUCKET.get(LIMIT_KEY);
  const data = object ? ((await object.json()) as { ids?: string[] }) : null;
  return Array.isArray(data?.ids) ? data.ids : [];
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
        out.openrouter = { ok: true, message: left === null ? "Key accepted."
          : `Key accepted. Spending limit left on this key: $${left.toFixed(2)}.` };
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
    // The signing secret is the site's own user name and password; with either missing nobody gets in.
    const secret = env.AUTH_USER && env.AUTH_PASSWORD ? `${env.AUTH_USER}\n${env.AUTH_PASSWORD}` : "";
    if (path === "/api/login" && request.method === "POST") {
      let body: { user?: unknown; password?: unknown } = {};
      try { body = (await request.json()) as typeof body; } catch { /* treated as wrong credentials */ }
      if (!secret || !credentialsMatch(body.user, body.password, env.AUTH_USER, env.AUTH_PASSWORD)) {
        await scheduler.wait(500); // slows down guessing
        return Response.json({ error: "Wrong user name or password." }, { status: 401, headers: { "Cache-Control": "no-store" } });
      }
      return Response.json({ ok: true }, { headers: {
        "Set-Cookie": sessionCookie(await newSession(secret, Date.now()), SESSION_SECONDS), "Cache-Control": "no-store" } });
    }
    if (path === "/api/logout" && request.method === "POST") {
      return Response.json({ ok: true }, { headers: { "Set-Cookie": sessionCookie("", 0), "Cache-Control": "no-store" } });
    }
    const signedIn = (await sessionValid(request.headers.get("cookie"), secret, Date.now()))
      || authorized(request.headers.get("authorization"), env.AUTH_USER, env.AUTH_PASSWORD);
    if (path === "/login") {
      if (signedIn) return new Response(null, { status: 302, headers: { Location: "/", "Cache-Control": "no-store" } });
      return env.ASSETS.fetch(request);
    }
    if (!signedIn) {
      if (path.startsWith("/api/")) {
        return Response.json({ error: "Sign in first." }, { status: 401, headers: { "Cache-Control": "no-store" } });
      }
      return new Response(null, { status: 302, headers: { Location: "/login", "Cache-Control": "no-store" } });
    }
    try {
      if (path === "/api/limit" && request.method === "GET") {
        const used = (await startedIds(env)).length, max = maxReviews(env);
        return json({ used, max, left: Math.max(0, max - used), keysRequired: true, signOut: true });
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
        if ((await startedIds(env)).length >= maxReviews(env)) return json({ error: LIMIT_MESSAGE }, 403);
        const id = crypto.randomUUID();
        return json({ id, uploadUrl: await presignedUpload(env, id) });
      }
      if (path === "/api/reviews" && request.method === "POST") {
        const body = (await request.json()) as { id?: string; openrouterKey?: string; geminiKey?: string; efforts?: unknown };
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
        const existing = await env.BUCKET.get(`jobs/${id}/job.json`);
        const existingJob = existing ? ((await existing.json()) as any) : null;
        if (!existingJob || existingJob.status !== "done") {
          // Reviews run on the visitor's own keys. They are passed on in memory and never written anywhere.
          if (!openrouterKey) return json({ error: "Enter your OpenRouter API key to run a review." }, 400);
          if (openrouterKey.length > 300 || geminiKey.length > 300) return json({ error: "That key is too long." }, 400);
          const problem = await keyProblem(openrouterKey, geminiKey);
          if (problem) return json({ error: problem }, 400);
          const ids = await startedIds(env);
          if (!ids.includes(id)) { // running the same video again does not use another place
            if (ids.length >= maxReviews(env)) return json({ error: LIMIT_MESSAGE }, 403);
            await env.BUCKET.put(LIMIT_KEY, JSON.stringify({ ids: [...ids, id] }),
              { httpMetadata: { contentType: "application/json" } });
          }
          await env.BUCKET.put(`jobs/${id}/job.json`, JSON.stringify({
            id, status: "queued", stage: "", progress: 0, heartbeat: Date.now() / 1000, review: null, error: null,
          }), { httpMetadata: { contentType: "application/json" } });
          const r = await runner(env).fetch("http://runner/jobs", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, mode: "best", openrouter_key: openrouterKey, gemini_key: geminiKey,
              efforts: levels.efforts }),
          });
          if (!r.ok) return json({ error: "The review worker could not start. Please try again." }, 503);
        }
        return json({ id });
      }
      const m = /^\/api\/reviews\/([0-9a-f-]{8,64})(\/video|\/evidence\/([\w.-]+\.jpg))?$/.exec(path);
      if (m && request.method === "GET") {
        const id = m[1];
        if (m[2] === "/video") return serveObject(env, `jobs/${id}/proxy.mp4`, "video/mp4", request);
        if (m[3]) return serveObject(env, `jobs/${id}/evidence/${m[3]}`, "image/jpeg", request);
        const object = await env.BUCKET.get(`jobs/${id}/job.json`);
        if (!object) return json({ error: "Not found." }, 404);
        return json(jobView(await object.json(), Date.now()));
      }
      if (path.startsWith("/api/")) return json({ error: "Not found." }, 404);
      return env.ASSETS.fetch(request);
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
