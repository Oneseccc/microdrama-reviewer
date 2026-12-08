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
