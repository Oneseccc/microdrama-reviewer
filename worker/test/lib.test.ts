import { expect, test } from "vitest";
import { addressKey, blockLength, credentialsMatch, guardLook, guardMessage, guardStep, jobView, LOGIN_TRIES, newSession,
  parseRange, raisedEfforts, SESSION_COOKIE, sessionValid, signingSecret, TESTED_EFFORTS, type GuardState } from "../src/lib";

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
