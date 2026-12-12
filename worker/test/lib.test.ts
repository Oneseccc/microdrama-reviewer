import { expect, test } from "vitest";
import { addressKey, blockLength, credentialsMatch, guardLook, guardMessage, guardStep, jobView, LOGIN_TRIES,
  newSession, parseRange, placeState, placesUsed, raisedEfforts, readPlaces, SESSION_COOKIE, sessionValid,
  signingSecret, takePlace, TESTED_EFFORTS, freeLimits, leavePlace, type GuardState } from "../src/lib";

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

const DAY = 24 * 3600_000;
/** Feeds sign-in tries one after another, as the object for one address does. */
function tries(results: boolean[], start = 1_000_000, blockMs = DAY, gapMs = 1000) {
  let state: GuardState | null = null;
  const answers = results.map((ok, i) => {
    const step = guardStep(state, ok, start + i * gapMs, blockMs);
    state = step.state;
    return step.answer;
  });
  return { state: state as GuardState | null, answers };
}

test("an address gets three wrong sign-ins and the third one blocks it", () => {
  expect(LOGIN_TRIES).toBe(3);
  const { answers } = tries([false, false, false]);
  expect(answers.map((a) => [a.allowed, a.blocked, a.left])).toEqual([[false, false, 2], [false, false, 1], [false, true, 0]]);
  expect(answers[2].until).toBe(1_000_000 + 2000 + DAY);
});

test("a blocked address is refused even with the right password, and more tries do not move the end of the block", () => {
  const { answers } = tries([false, false, false, true, false, true]);
  expect(answers.slice(3).map((a) => [a.allowed, a.blocked])).toEqual([[false, true], [false, true], [false, true]]);
  expect(new Set(answers.slice(2).map((a) => a.until)).size).toBe(1);
});

test("the right password within the three tries gets in and forgets the wrong tries before it", () => {
  const { state, answers } = tries([false, false, true, false, false]);
  expect(answers[2]).toEqual({ allowed: true, blocked: false, left: 3, until: null });
  expect(answers[4]).toMatchObject({ allowed: false, blocked: false, left: 1 });
  expect(state).toEqual({ fails: 2, blockedAt: null });
});

test("wrong tries do not run out with time, however far apart they are", () => {
  const { answers } = tries([false, false, false], 1_000_000, DAY, 40 * DAY);
  expect(answers[2].blocked).toBe(true);
});

test("a block ends after its time and the address then has three tries again", () => {
  const { state } = tries([false, false, false]);
  const blockedAt = state!.blockedAt!;
  expect(guardLook(state, blockedAt + DAY - 1, DAY)).toMatchObject({ blocked: true, left: 0 });
  expect(guardLook(state, blockedAt + DAY, DAY)).toEqual({ allowed: false, blocked: false, left: 3, until: null });
  expect(guardStep(state, true, blockedAt + DAY - 1, DAY).answer.allowed).toBe(false);
  expect(guardStep(state, true, blockedAt + DAY, DAY).answer.allowed).toBe(true);
  expect(guardStep(state, false, blockedAt + DAY, DAY).answer).toMatchObject({ blocked: false, left: 2 });
});

test("with a block length of 0 the block has no end", () => {
  const { state, answers } = tries([false, false, false], 1_000_000, 0);
  expect(answers[2]).toEqual({ allowed: false, blocked: true, left: 0, until: null });
  expect(guardStep(state, true, 1_000_000 + 3650 * DAY, 0).answer).toMatchObject({ allowed: false, blocked: true });
});

test("looking at an address counts nothing", () => {
  expect(guardLook(null, 5, DAY)).toEqual({ allowed: false, blocked: false, left: 3, until: null });
  const { state } = tries([false]);
  expect(guardLook(state, 5, DAY).left).toBe(2);
  expect(guardLook(state, 5, DAY).left).toBe(2);
});

test("the block length setting", () => {
  expect(blockLength(undefined)).toBe(DAY);
  expect(blockLength("")).toBe(DAY);
  expect(blockLength("1")).toBe(3600_000);
  expect(blockLength("0")).toBe(0);
  expect(blockLength("-3")).toBe(DAY);
  expect(blockLength("soon")).toBe(DAY);
});

test("wrong sign-ins are counted per IPv4 address and per IPv6 /64 range", () => {
  expect(addressKey("203.0.113.7")).toBe("203.0.113.7");
  expect(addressKey(" 203.0.113.7 ")).toBe("203.0.113.7");
  expect(addressKey("::ffff:203.0.113.7")).toBe("203.0.113.7");
  expect(addressKey("2001:db8:12:3400:aaaa:bbbb:cccc:dddd")).toBe("2001:db8:12:3400::/64");
  expect(addressKey("2001:0DB8:0012:3400::1")).toBe("2001:db8:12:3400::/64");
  expect(addressKey("2001:db8:12:3400:ffff:ffff:ffff:ffff")).toBe(addressKey("2001:db8:12:3400::"));
  expect(addressKey("2001:db8::1")).toBe("2001:db8:0:0::/64");
  expect(addressKey("2001:db8:0:1::1")).not.toBe(addressKey("2001:db8::1"));
  expect(addressKey("::1")).toBe("0:0:0:0::/64");
  expect(addressKey(null)).toBe("unknown");
  expect(addressKey("")).toBe("unknown");
});

test("the sentence for a wrong or refused sign-in says what is left", () => {
  const { answers } = tries([false, false, false]);
  expect(guardMessage(answers[0], DAY)).toBe("Wrong user name or password. 2 tries left before this network address is blocked.");
  expect(guardMessage(answers[1], DAY)).toBe("Wrong user name or password. 1 try left before this network address is blocked.");
  expect(guardMessage(answers[2], DAY)).toBe("Too many wrong sign-ins. This network address is blocked for 24 hours.");
  expect(guardMessage(answers[2], 0)).toBe("Too many wrong sign-ins. This network address is blocked until the site owner lifts the block.");
});

test("sessions are signed with a secret of their own, so a guessed password cannot be tried out by forging a cookie", async () => {
  const random = "r".repeat(64), now = 1_800_000_000_000;
  const secret = signingSecret(random, "microdrama", "pw");
  expect(secret).not.toBe("");
  const expiry = Math.floor(now / 1000) + 600;
  // What somebody who guessed the password, but does not have the random part, could sign with.
  for (const guess of ["microdrama\npw", "\nmicrodrama\npw", "pw"]) {
    const cookie = `${SESSION_COOKIE}=${await newSession(guess, now, 600)}`;
    expect(cookie.startsWith(`${SESSION_COOKIE}=${expiry}.`)).toBe(true);
    expect(await sessionValid(cookie, secret, now)).toBe(false);
  }
  expect(await sessionValid(`${SESSION_COOKIE}=${await newSession(secret, now, 600)}`, secret, now)).toBe(true);
  // Changing the password signs everybody out.
  expect(await sessionValid(`${SESSION_COOKIE}=${await newSession(secret, now, 600)}`, signingSecret(random, "microdrama", "new"), now)).toBe(false);
});

test("without the session secret, a long enough one, or the site's sign-in details, nobody gets in", async () => {
  expect(signingSecret(undefined, "microdrama", "pw")).toBe("");
  expect(signingSecret("short", "microdrama", "pw")).toBe("");
  expect(signingSecret("r".repeat(64), undefined, "pw")).toBe("");
  expect(signingSecret("r".repeat(64), "microdrama", "")).toBe("");
  const cookie = `${SESSION_COOKIE}=${await newSession("microdrama pw", 1_800_000_000_000, 600)}`;
  expect(await sessionValid(cookie, signingSecret(undefined, "microdrama", "pw"), 1_800_000_000_000)).toBe(false);
});

const NOW = 2_000_000_000_000; // milliseconds
const job = (status: string, secondsAgo: number) =>
  ({ id: "a", status, stage: "", progress: 0, heartbeat: (NOW - secondsAgo * 1000) / 1000, review: null, error: null });

test("a finished review keeps its place and a failed one gives it back", () => {
  const place = { id: "a", at: NOW - 600_000 };
  expect(placeState(place, job("done", 500), NOW)).toBe("done");
  expect(placeState(place, job("failed", 500), NOW)).toBe("free");
});

test("a review that is waiting or running holds one place until it ends", () => {
  const place = { id: "a", at: NOW - 600_000 };
  expect(placeState(place, job("queued", 5), NOW)).toBe("running");
  expect(placeState(place, job("running", 20), NOW)).toBe("running");
  // the worker stopped writing: the page reports that review failed, so the place is free again
  expect(placeState(place, job("running", 200), NOW)).toBe("free");
});

test("a place taken a moment ago counts before the review's record is written", () => {
  expect(placeState({ id: "a", at: NOW - 2_000 }, null, NOW)).toBe("running");
  expect(placeState({ id: "a", at: NOW - 200_000 }, null, NOW)).toBe("free");
  // a failed video started again: the record in storage is still the old failure
  const old = job("failed", 900);
  expect(placeState({ id: "a", at: NOW - 2_000, seen: old.heartbeat }, old, NOW)).toBe("running");
  // the new review failed at once, whatever the worker's clock says: its record is a different one
  expect(placeState({ id: "a", at: NOW - 2_000, seen: old.heartbeat }, job("failed", 30), NOW)).toBe("free");
});

test("places are read from the new record and from the older list of ids", () => {
  expect(readPlaces({ places: [{ id: "a", at: 5, seen: 3 }, { id: "b", at: 6 }, { id: 7 }, null] }))
    .toEqual([{ id: "a", at: 5, seen: 3 }, { id: "b", at: 6, seen: null }]);
  expect(readPlaces({ ids: ["a", "b"] })).toEqual([{ id: "a", at: 0 }, { id: "b", at: 0 }]);
  expect(readPlaces(null)).toEqual([]);
  // an older place has no time; its review's record decides alone
  expect(placeState({ id: "a", at: 0 }, job("failed", 900), NOW)).toBe("free");
  expect(placeState({ id: "a", at: 0 }, job("done", 900), NOW)).toBe("done");
});

/** Enough of an R2 bucket for the limit: objects with a version, and a write that can be made conditional. */
function fakeBucket(start: Record<string, unknown> = {}) {
  const objects = new Map<string, { text: string; etag: string }>();
  let version = 0;
  const set = (key: string, value: unknown) => objects.set(key, { text: JSON.stringify(value), etag: "v" + ++version });
  for (const [key, value] of Object.entries(start)) set(key, value);
  const bucket = {
    conditionalWrites: 0,
    beforePut: null as null | (() => void),
    async get(key: string) {
      const o = objects.get(key);
      return o ? { etag: o.etag, json: async () => JSON.parse(o.text) } : null;
    },
    async put(key: string, text: string, options?: { onlyIf?: { etagMatches?: string } }) {
      const hook = bucket.beforePut; bucket.beforePut = null; hook?.();
      const want = options?.onlyIf?.etagMatches;
      if (want) { bucket.conditionalWrites++; if (objects.get(key)?.etag !== want) return null; }
      objects.set(key, { text, etag: "v" + ++version });
      return {};
    },
  };
  return { bucket: bucket as any, set, read: (key: string) => JSON.parse(objects.get(key)!.text), state: bucket };
}
const setJob = (b: ReturnType<typeof fakeBucket>, id: string, status: string, secondsAgo: number) =>
  b.set(`jobs/${id}/job.json`, { ...job(status, secondsAgo), id });

test("places fill up to the limit and the next video is refused", async () => {
  const b = fakeBucket();
  for (const id of ["v1", "v2", "v3"]) {
    expect(await takePlace(b.bucket, id, 3, () => NOW)).toBe(true);
    setJob(b, id, "queued", 0);
  }
  expect(await placesUsed(b.bucket, NOW)).toEqual({ used: 3, running: 3 });
  expect(await takePlace(b.bucket, "v4", 3, () => NOW)).toBe(false);
});

test("a running review counts as one place, a finished one keeps it and a failed one frees it", async () => {
  const b = fakeBucket();
  for (const id of ["v1", "v2", "v3"]) { await takePlace(b.bucket, id, 3, () => NOW); setJob(b, id, "running", 5); }
  setJob(b, "v1", "done", 5);
  expect(await placesUsed(b.bucket, NOW)).toEqual({ used: 3, running: 2 });
  setJob(b, "v2", "failed", 5);
  expect(await placesUsed(b.bucket, NOW)).toEqual({ used: 2, running: 1 });
  expect(await takePlace(b.bucket, "v4", 3, () => NOW)).toBe(true);  // takes the place the failed review gave back
  expect(b.read("limits/reviews.json").places.map((p: any) => p.id)).toEqual(["v1", "v3", "v4"]);
});

test("starting a failed video again uses one place, not two", async () => {
  const b = fakeBucket();
  await takePlace(b.bucket, "v1", 3, () => NOW - 600_000);
  setJob(b, "v1", "failed", 500);
  expect(await takePlace(b.bucket, "v1", 3, () => NOW)).toBe(true);
  expect(b.read("limits/reviews.json").places).toEqual([{ id: "v1", at: NOW, seen: (NOW - 500_000) / 1000 }]);
  expect(await placesUsed(b.bucket, NOW + 1000)).toEqual({ used: 1, running: 1 });  // counted before its new record is written
});

test("the older list of started ids still counts, minus the reviews that failed", async () => {
  const b = fakeBucket({ "limits/reviews.json": { ids: ["v1", "v2", "v3"] } });
  setJob(b, "v1", "done", 9000); setJob(b, "v2", "failed", 9000); setJob(b, "v3", "running", 9000);  // v3: a worker that died
  expect(await placesUsed(b.bucket, NOW)).toEqual({ used: 1, running: 0 });
});

test("two visitors cannot take the last place together", async () => {
  const b = fakeBucket();
  await takePlace(b.bucket, "v1", 2, () => NOW); setJob(b, "v1", "running", 1);
  // while v2's write is on its way, another visitor takes the last place
  b.state.beforePut = () => { b.set("limits/reviews.json", { places: [{ id: "v1", at: NOW, seen: null }, { id: "other", at: NOW, seen: null }] }); };
  expect(await takePlace(b.bucket, "v2", 2, () => NOW)).toBe(false);
  expect(b.read("limits/reviews.json").places.map((p: any) => p.id)).toEqual(["v1", "other"]);
  expect(b.state.conditionalWrites).toBe(1);
});

test("the reasons a provider gave are passed on to the page", () => {
  const said = ["defects: Google 429: Your prepayment credits are depleted."];
  expect(jobView({ id: "a", status: "running", heartbeat: NOW / 1000, warnings: said }, NOW).warnings).toEqual(said);
  expect(jobView({ id: "a", status: "running", heartbeat: NOW / 1000 }, NOW).warnings).toEqual([]);
});

test("a video started again on the visitor's own keys gives its place back", async () => {
  const b = fakeBucket();
  for (const id of ["v1", "v2", "v3"]) { await takePlace(b.bucket, id, 3, () => NOW); setJob(b, id, "running", 5); }
  await leavePlace(b.bucket, "v2");
  expect(b.read("limits/reviews.json").places.map((p: { id: string }) => p.id)).toEqual(["v1", "v3"]);
  expect(await placesUsed(b.bucket, NOW)).toEqual({ used: 2, running: 2 });
  const writes = b.state.conditionalWrites;
  await leavePlace(b.bucket, "never-had-one");
  expect(b.state.conditionalWrites).toBe(writes);  // nothing to give back: the record is left alone
  await leavePlace(fakeBucket().bucket, "v1");  // no record at all
});

test("the limits of the site's own keys come from the settings, and broken settings fall back", () => {
  expect(freeLimits("100", "100")).toEqual({ seconds: 100, megabytes: 100, bytes: 104857600 });
  expect(freeLimits("180", "50")).toEqual({ seconds: 180, megabytes: 50, bytes: 52428800 });
  expect(freeLimits(undefined, "")).toEqual({ seconds: 100, megabytes: 100, bytes: 104857600 });
  expect(freeLimits("zero", "-5")).toEqual({ seconds: 100, megabytes: 100, bytes: 104857600 });
});
