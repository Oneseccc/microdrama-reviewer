import { DurableObject } from "cloudflare:workers";
import type { Env } from "./index";

const PORT = 8080;
const INACTIVITY_TIMEOUT_MS = 15 * 60 * 1000;
const ALARM_MS = 60 * 1000;

/** Owns the one container that runs the Python pipeline: starts it, waits for it, keeps it alive during a review. */
export class ReviewRunner extends DurableObject<Env> {
  private starting: Promise<void> | undefined;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    const container = ctx.container;
    if (container?.running) {
      // A restarted Durable Object starts without a timeout; set it again.
      void ctx.blockConcurrencyWhile(() => container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS));
    }
  }

  async fetch(request: Request): Promise<Response> {
    this.starting ??= this.startAndWait().finally(() => {
      this.starting = undefined;
    });
    try {
      await this.starting;
    } catch (error) {
      return Response.json({ error: "The review worker could not start. Please try again." }, { status: 503 });
    }
    const url = new URL(request.url);
    const forwarded = new Request(`http://container${url.pathname}`, request);
    forwarded.headers.delete("host");
    const response = await this.ctx.container!.getTcpPort(PORT).fetch(forwarded);
    if (url.pathname === "/jobs") {
      await this.ctx.storage.setAlarm(Date.now() + ALARM_MS);
    }
    return response;
  }

  /** Work inside the container does not count as activity, so check on it every minute while a review runs. */
  async alarm(): Promise<void> {
    const container = this.ctx.container;
    if (!container?.running) return;
    try {
      const r = await container.getTcpPort(PORT).fetch("http://container/health");
      const health = (await r.json()) as { busy: boolean; queued: number };
      if (health.busy || health.queued > 0) {
        await this.ctx.storage.setAlarm(Date.now() + ALARM_MS);
      }
    } catch {
      await this.ctx.storage.setAlarm(Date.now() + ALARM_MS);
    }
  }

  private async startAndWait(): Promise<void> {
    const container = this.ctx.container;
    if (!container) throw new Error("No container is configured for this Durable Object");
    if (!container.running) {
      const env = this.env;
      container.start({
        image: container.images.base,
        instance: "standard-3",
        enableInternet: true,
        env: {
          // With the site's own keys a visitor's keys are optional; without them each review must bring its own.
          ...(env.OPENROUTER_API_KEY
            ? { OPENROUTER_API_KEY: env.OPENROUTER_API_KEY, GEMINI_API_KEY: env.GEMINI_API_KEY ?? "" }
            : { REQUIRE_USER_KEYS: "1" }),
          R2_ACCOUNT_ID: env.R2_ACCOUNT_ID ?? "",
          R2_ACCESS_KEY_ID: env.R2_ACCESS_KEY_ID ?? "",
          R2_SECRET_ACCESS_KEY: env.R2_SECRET_ACCESS_KEY ?? "",
          R2_BUCKET: env.R2_BUCKET_NAME,
          BACKEND: env.BACKEND,
          DEFECT_STRATEGY: env.DEFECT_STRATEGY,
          LIPSYNC_STRATEGY: env.LIPSYNC_STRATEGY,
          ...(env.REVIEWER_PROFILE ? { REVIEWER_PROFILE: env.REVIEWER_PROFILE } : {}),
          ...(env.GOOGLE_CONCURRENCY ? { GOOGLE_CONCURRENCY: env.GOOGLE_CONCURRENCY } : {}),
          ...(env.OPENROUTER_CONCURRENCY ? { OPENROUTER_CONCURRENCY: env.OPENROUTER_CONCURRENCY } : {}),
          ...(env.PARALLEL_REVIEWS ? { PARALLEL_REVIEWS: env.PARALLEL_REVIEWS } : {}),
          WORK_DIR: "/tmp/work",
        },
      } as any);
    }
    const port = container.getTcpPort(PORT);
    let lastError: unknown;
    for (let attempt = 0; attempt < 240; attempt++) {
      try {
        const r = await port.fetch("http://container/health", { signal: AbortSignal.timeout(2_000) });
        if (r.ok) {
          await r.body?.cancel();
          await container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS);
          return;
        }
        lastError = new Error(`health returned ${r.status}`);
      } catch (error) {
        lastError = error;
      }
      await scheduler.wait(500);
    }
    throw new Error("Container did not become ready", { cause: lastError });
  }
}
