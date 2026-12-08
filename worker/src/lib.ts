export type JobView = {
  id: string;
  status: "queued" | "running" | "done" | "failed";
  stage: string;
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
