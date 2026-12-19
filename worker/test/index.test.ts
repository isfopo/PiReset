import { SELF, env } from "cloudflare:test";
import { describe, expect, it } from "vitest";

const base = "https://example.com";

function pollBody(extra: Record<string, unknown> = {}): RequestInit {
  return {
    method: "POST",
    body: JSON.stringify({
      power: "on",
      uptime_s: 42,
      last_action: "boot",
      fw: "test",
      job: null,
      ...extra,
    }),
  };
}

describe("PiReset worker", () => {
  it("rejects bad tokens everywhere", async () => {
    expect((await SELF.fetch(`${base}/status?tok=wrong`)).status).toBe(403);
    expect(
      (await SELF.fetch(`${base}/cmd?tok=wrong&action=cycle`)).status,
    ).toBe(403);
    expect(
      (
        await SELF.fetch(`${base}/poll?tok=wrong`, {
          method: "POST",
          body: "{}",
        })
      ).status,
    ).toBe(403);
    expect((await SELF.fetch(base)).status).toBe(403);
  });

  it("404s unknown paths with a good token", async () => {
    const res = await SELF.fetch(`${base}/nope?tok=${env.TOKEN}`);
    expect(res.status).toBe(404);
  });

  it("rejects invalid actions and clamps secs", async () => {
    const bad = await SELF.fetch(`${base}/cmd?tok=${env.TOKEN}&action=reboot`);
    expect(bad.status).toBe(400);

    const res = await SELF.fetch(
      `${base}/cmd?tok=${env.TOKEN}&action=cycle&secs=99`,
    );
    expect(res.status).toBe(200);
    const { queued } = await res.json<{ queued: { secs: number } }>();
    expect(queued.secs).toBe(30);
  });

  it("queues a restart, delivers on poll, clears on ack", async () => {
    const r = await SELF.fetch(`${base}/cmd?tok=${env.TOKEN}&action=restart`, {
      method: "POST",
    });
    expect(r.status).toBe(200);
    const { queued } = await r.json<{
      queued: { id: string; action: string };
    }>();
    expect(queued.action).toBe("restart");

    const p1 = await SELF.fetch(`${base}/poll?tok=${env.TOKEN}`, pollBody());
    const b1 = await p1.json<{
      cmd: { id: string } | null;
      acked: string | null;
    }>();
    expect(b1.cmd?.id).toBe(queued.id);
    expect(b1.acked).toBeNull();

    const p2 = await SELF.fetch(
      `${base}/poll?tok=${env.TOKEN}`,
      pollBody({ ack: queued.id }),
    );
    const b2 = await p2.json<{ cmd: unknown; acked: string | null }>();
    expect(b2.acked).toBe(queued.id);
    expect(b2.cmd).toBeNull();

    const p3 = await SELF.fetch(`${base}/poll?tok=${env.TOKEN}`, pollBody());
    const b3 = await p3.json<{ cmd: unknown }>();
    expect(b3.cmd).toBeNull();
  });

  it("status reflects device state, seen age and log", async () => {
    await SELF.fetch(
      `${base}/poll?tok=${env.TOKEN}`,
      pollBody({ last_action: "restart: ok", power: "off" }),
    );
    const s = await (
      await SELF.fetch(`${base}/status?tok=${env.TOKEN}`)
    ).json<{
      pico: { last_action: string; power: string } | null;
      pico_seen_s_ago: number | null;
      log: { ev: string }[];
    }>();
    expect(s.pico?.last_action).toBe("restart: ok");
    expect(s.pico?.power).toBe("off");
    expect(s.pico_seen_s_ago).toBeGreaterThanOrEqual(0);
    expect(Array.isArray(s.log)).toBe(true);
  });

  it("serves the UI page", async () => {
    const res = await SELF.fetch(`${base}/ui?tok=${env.TOKEN}`);
    expect(res.status).toBe(200);
    expect((res.headers.get("content-type") ?? "").includes("text/html")).toBe(
      true,
    );
    expect((await res.text()).includes("Restart (graceful)")).toBe(true);
  });
});
