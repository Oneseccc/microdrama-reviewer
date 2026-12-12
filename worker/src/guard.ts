import { DurableObject } from "cloudflare:workers";
import type { Env } from "./index";
import { blockLength, guardLook, guardStep, type GuardAnswer, type GuardState } from "./lib";

const KEY = "state";

/**
 * Remembers the wrong sign-ins of one network address. There is one object per address, and an object works
 * through its calls one at a time, so tries sent together are still counted one after another: no two of them
 * can both be "the third".
 */
export class LoginGuard extends DurableObject<Env> {
  /** Counts one sign-in try and says whether it gets in. */
  record(ok: boolean): GuardAnswer {
    const kv = this.ctx.storage.kv;
    const { state, answer } = guardStep(kv.get<GuardState>(KEY) ?? null, ok, Date.now(), blockLength(this.env.LOGIN_BLOCK_HOURS));
    if (state) kv.put(KEY, state);
    else kv.delete(KEY);
    return answer;
  }

  /** What this address would be told now. Counts nothing. */
  look(): GuardAnswer {
    return guardLook(this.ctx.storage.kv.get<GuardState>(KEY) ?? null, Date.now(), blockLength(this.env.LOGIN_BLOCK_HOURS));
  }
}
