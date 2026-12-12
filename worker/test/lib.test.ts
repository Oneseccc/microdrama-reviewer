import { expect, test } from "vitest";
import { authorized, credentialsMatch, jobView, newSession, parseRange, raisedEfforts, SESSION_COOKIE, sessionValid,
  TESTED_EFFORTS } from "../src/lib";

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

test("the state of every stage is passed on, and a job from before stages were reported has none", () => {
  const stages = { speech: "done", defects: "running", factsheets: "running", verify: "waiting" };
  expect(jobView({ id: "a", status: "running", stage: "factsheets", stages, progress: 0.2, heartbeat: 1000 }, 1000 * 1000).stages)
    .toEqual(stages);
  expect(jobView({ id: "a", status: "running", stage: "s", progress: 0.1, heartbeat: 1000 }, 1000 * 1000).stages).toEqual({});
});

test("range parsing", () => {
  expect(parseRange("bytes=0-99", 1000)).toEqual({ offset: 0, length: 100 });
  expect(parseRange("bytes=900-", 1000)).toEqual({ offset: 900, length: 100 });
  expect(parseRange("bytes=-100", 1000)).toEqual({ offset: 900, length: 100 });
  expect(parseRange("bytes=0-5000", 1000)).toEqual({ offset: 0, length: 1000 });
  expect(parseRange(null, 1000)).toBeNull();
  expect(parseRange("bytes=5000-", 1000)).toBeNull();
});

test("sign-in accepts only the right user and password", () => {
  const header = (u: string, p: string) => "Basic " + btoa(u + ":" + p);
  expect(authorized(header("microdrama", "s3cret:with-colon"), "microdrama", "s3cret:with-colon")).toBe(true);
  expect(authorized(header("microdrama", "wrong"), "microdrama", "s3cret:with-colon")).toBe(false);
  expect(authorized(header("someone", "s3cret:with-colon"), "microdrama", "s3cret:with-colon")).toBe(false);
  expect(authorized(null, "microdrama", "s3cret:with-colon")).toBe(false);
  expect(authorized("Basic !!!", "microdrama", "s3cret:with-colon")).toBe(false);
  expect(authorized(header("microdrama", ""), "microdrama", undefined)).toBe(false);
});

test("reasoning levels can be raised but never lowered", () => {
  expect(raisedEfforts(undefined)).toEqual({ efforts: {} });
  expect(raisedEfforts({ scene_critic: "high", factsheets: "low" })).toEqual({ efforts: { scene_critic: "high" } });
  expect(raisedEfforts({ scene_critic: "low" })).toHaveProperty("error");
  expect(raisedEfforts({ verify_frames: "minimal" })).toHaveProperty("error");
  expect(raisedEfforts({ map_model: "high" })).toHaveProperty("error");
  expect(raisedEfforts({ constructor: "high" })).toHaveProperty("error");
  expect(raisedEfforts("high")).toHaveProperty("error");
  for (const [step, level] of Object.entries(TESTED_EFFORTS)) expect(raisedEfforts({ [step]: level })).toEqual({ efforts: {} });
});

test("sign-in form checks both fields", () => {
  expect(credentialsMatch("microdrama", "pw", "microdrama", "pw")).toBe(true);
  expect(credentialsMatch("microdrama", "pw2", "microdrama", "pw")).toBe(false);
  expect(credentialsMatch("other", "pw", "microdrama", "pw")).toBe(false);
  expect(credentialsMatch("microdrama", "pw", undefined, undefined)).toBe(false);
  expect(credentialsMatch(undefined, 5, "microdrama", "pw")).toBe(false);
});

test("a session cookie is accepted until it expires and only with the right secret", async () => {
  const now = 1_800_000_000_000;
  const cookie = `other=1; ${SESSION_COOKIE}=${await newSession("user\npw", now, 60)}`;
  expect(await sessionValid(cookie, "user\npw", now + 59_000)).toBe(true);
  expect(await sessionValid(cookie, "user\npw", now + 61_000)).toBe(false);
  expect(await sessionValid(cookie, "user\nother", now)).toBe(false);
  expect(await sessionValid(cookie, "", now)).toBe(false);
  expect(await sessionValid(null, "user\npw", now)).toBe(false);
  const forged = `${SESSION_COOKIE}=${Math.floor(now / 1000) + 9999}.${"0".repeat(64)}`;
  expect(await sessionValid(forged, "user\npw", now)).toBe(false);
});
