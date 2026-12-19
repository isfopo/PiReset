/**
 * PiReset cloud relay — Cloudflare Worker + Durable Object mailbox.
 *
 *   you (from anywhere)                Pico W (at home)
 *   POST /cmd?tok=..&action=..         POST /poll?tok=.. (every 10 s)
 *            │                                   │
 *            ▼                                   ▼
 *   ┌──────────── Durable Object "mailbox" ────────────┐
 *   │  pending cmd   set on /cmd, delivered on /poll,  │
 *   │                 cleared on the device's next ack  │
 *   │  device state  refreshed on every /poll          │
 *   │  event log     commands, acks, expiries          │
 *   └──────────────────────────────────────────────────┘
 *
 * Why a Durable Object rather than Workers KV: KV is eventually consistent
 * (up to ~60 s to propagate between colos), which would make command
 * delivery laggy and nondeterministic. A DO is strongly consistent, so a
 * command queued now is visible to the very next poll. Free-tier quotas
 * (~10k requests/day at a 10 s poll cadence) are far below the 100k/day
 * Durable Object allowance on the Workers Free plan.
 */

import { DurableObject } from "cloudflare:workers";
import html from "./frontend/index.html";

export interface Env {
  MAILBOX: DurableObjectNamespace<PiResetMailbox>;
  TOKEN: string;
}

const ACTIONS = ["on", "off", "cycle", "restart"] as const;
export type Action = (typeof ACTIONS)[number];

/** Drop undelivered commands after 2 minutes (safety net if the Pico is down). */
const CMD_TTL_MS = 120_000;

export function isValidAction(v: unknown): v is Action {
  return typeof v === "string" && (ACTIONS as readonly string[]).includes(v);
}

export function clampSecs(v: unknown, fallback = 5): number {
  const n = typeof v === "number" ? v : parseInt(String(v ?? ""), 10);
  return Number.isFinite(n)
    ? Math.max(3, Math.min(30, Math.round(n)))
    : fallback;
}

function tokenOk(provided: string | null, expected: string): boolean {
  if (!provided || !expected) return false;
  const a = new TextEncoder().encode(provided);
  const b = new TextEncoder().encode(expected);
  return a.byteLength === b.byteLength && crypto.subtle.timingSafeEqual(a, b);
}

interface Cmd {
  id: string;
  action: Action;
  secs: number;
  created: number;
}
interface DeviceState {
  power: string | null;
  uptime_s: number;
  last_action: string;
  fw: string;
  job: JobSummary | null;
  at: number;
}
interface JobSummary {
  kind: string;
  stage: string;
  elapsed_s: number;
  boots: number;
}
interface LogEntry {
  ts: number;
  ev: string;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (!tokenOk(url.searchParams.get("tok"), env.TOKEN)) {
      return Response.json({ error: "bad token" }, { status: 403 });
    }
    const mailbox = env.MAILBOX.getByName("main");
    const path = url.pathname;

    // Phone-friendly control page: /ui?tok=<TOKEN>
    if (path === "/ui") {
      return new Response(html, {
        headers: { "content-type": "text/html; charset=utf-8" },
      });
    }

    if (path === "/" || path === "/status") {
      return Response.json(await mailbox.getStatus());
    }

    if (path === "/cmd") {
      let action: unknown = url.searchParams.get("action");
      let secsRaw: unknown = url.searchParams.get("secs");
      if (request.method === "POST") {
        const body = await request
          .json<Record<string, unknown>>()
          .catch(() => ({}) as Record<string, unknown>);
        action = body.action ?? action;
        secsRaw = body.secs ?? secsRaw;
      }
      if (!isValidAction(action)) {
        return Response.json(
          { error: "action must be on|off|cycle|restart" },
          { status: 400 },
        );
      }
      const queued = await mailbox.setCmd(action, clampSecs(secsRaw));
      return Response.json({
        queued,
        note: "device polls every 10 s; watch /status or /ui for progress",
      });
    }

    if (path === "/poll" && request.method === "POST") {
      const body = await request
        .json<Record<string, unknown>>()
        .catch(() => ({}) as Record<string, unknown>);
      return Response.json(await mailbox.poll(body));
    }

    return Response.json({ error: "not found" }, { status: 404 });
  },
};

export class PiResetMailbox extends DurableObject<Env> {
  async setCmd(action: Action, secs: number): Promise<Cmd> {
    const cmd: Cmd = {
      id: crypto.randomUUID(),
      action,
      secs,
      created: Date.now(),
    };
    await this.ctx.storage.put("cmd", cmd);
    await this.log(`cmd ${action}${action === "cycle" ? ` ${secs}s` : ""}`);
    return cmd;
  }

  /**
   * Device poll: deliver any pending command, accept an ack for the
   * previous one, and refresh the reported device state.
   * Races between /cmd and /poll are benign: the ack only clears a command
   * whose id it matches, so a freshly queued command is never lost to a
   * stale ack. Concurrent /cmd calls can drop a log line at worst.
   */
  async poll(
    body: Record<string, unknown>,
  ): Promise<{ cmd: Cmd | null; acked: string | null }> {
    const now = Date.now();

    let acked: string | null = null;
    let cmd = await this.expireStale(now);
    const ack = typeof body.ack === "string" ? body.ack : null;
    if (ack && cmd && cmd.id === ack) {
      await this.ctx.storage.delete("cmd");
      await this.log(`done ${cmd.action}`);
      acked = ack;
      cmd = null;
    }

    const state: DeviceState = {
      power: body.power === "on" ? "on" : body.power === "off" ? "off" : null,
      uptime_s: Number(body.uptime_s ?? 0),
      last_action: String(body.last_action ?? ""),
      fw: String(body.fw ?? ""),
      job: (body.job as JobSummary | null | undefined) ?? null,
      at: now,
    };
    await this.ctx.storage.put("state", state);
    return { cmd, acked };
  }

  async getStatus() {
    const now = Date.now();
    const [cmd, state, log] = await Promise.all([
      this.expireStale(now),
      this.ctx.storage.get<DeviceState>("state"),
      this.ctx.storage.get<LogEntry[]>("log"),
    ]);
    return {
      now,
      pending: cmd,
      pico: state ?? null,
      pico_seen_s_ago: state ? Math.round((now - state.at) / 1000) : null,
      log: log ?? [],
    };
  }

  private async expireStale(now: number): Promise<Cmd | null> {
    const cmd = await this.ctx.storage.get<Cmd>("cmd");
    if (!cmd) return null;
    if (now - cmd.created > CMD_TTL_MS) {
      await this.ctx.storage.delete("cmd");
      await this.log(`expired ${cmd.action}`);
      return null;
    }
    return cmd;
  }

  private async log(ev: string): Promise<void> {
    const entries = (await this.ctx.storage.get<LogEntry[]>("log")) ?? [];
    entries.unshift({ ts: Date.now(), ev });
    await this.ctx.storage.put("log", entries.slice(0, 25));
  }
}
