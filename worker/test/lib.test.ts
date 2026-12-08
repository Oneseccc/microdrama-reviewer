import { expect, test } from "vitest";
import { jobView, parseRange } from "../src/lib";

test("stale running job is reported failed", () => {
  const v = jobView({ id: "a", status: "running", stage: "verify", progress: 0.8, heartbeat: 1000, review: null, error: null },
    1000 * 1000 + 181_000);
  expect(v.status).toBe("failed");
  expect(v.error).toBe("The review worker restarted. Please run it again.");
});

test("fresh running job and finished job pass through", () => {
  expect(jobView({ id: "a", status: "running", stage: "s", progress: 0.1, heartbeat: 1000, review: null, error: null },
    1000 * 1000 + 5_000).status).toBe("running");
  expect(jobView({ id: "a", status: "done", stage: "", progress: 1, heartbeat: 1, review: {}, error: null }, 9e12).status)
    .toBe("done");
});

test("range parsing", () => {
  expect(parseRange("bytes=0-99", 1000)).toEqual({ offset: 0, length: 100 });
  expect(parseRange("bytes=900-", 1000)).toEqual({ offset: 900, length: 100 });
  expect(parseRange("bytes=-100", 1000)).toEqual({ offset: 900, length: 100 });
  expect(parseRange("bytes=0-5000", 1000)).toEqual({ offset: 0, length: 1000 });
  expect(parseRange(null, 1000)).toBeNull();
  expect(parseRange("bytes=5000-", 1000)).toBeNull();
});
