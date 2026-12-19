import type { Env as WorkerEnv } from "../src/index";

// @cloudflare/vitest-plugin types the `env` exports of "cloudflare:test" and
// "cloudflare:workers" as the global Cloudflare.Env interface (the old
// pool-workers `ProvidedEnv` module augmentation no longer applies). Augment
// that global with this Worker's bindings and vars so tests see MAILBOX/TOKEN.
declare global {
  namespace Cloudflare {
    interface Env extends WorkerEnv {}
  }
}
