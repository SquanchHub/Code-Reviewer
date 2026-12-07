import { describe, expect, it } from "vitest";

import { formatClock, remainingSeconds } from "./clock.ts";

describe("remainingSeconds", () => {
  it("counts down from the last sync", () => {
    expect(remainingSeconds(600, { elapsedS: 100, at: 1_000 }, 1_000)).toBe(500);
    expect(remainingSeconds(600, { elapsedS: 100, at: 1_000 }, 31_000)).toBe(470);
  });

  it("is exactly 0 when the budget is used up, and never negative", () => {
    expect(remainingSeconds(600, { elapsedS: 600, at: 0 }, 0)).toBe(0);
    expect(remainingSeconds(600, { elapsedS: 590, at: 0 }, 10_000)).toBe(0);
    expect(remainingSeconds(600, { elapsedS: 900, at: 0 }, 60_000)).toBe(0);
  });

  it("expires once local time passes the budget", () => {
    const sync = { elapsedS: 540, at: 5_000 };
    expect(remainingSeconds(600, sync, 5_000 + 59_999)).toBeGreaterThan(0);
    expect(remainingSeconds(600, sync, 5_000 + 60_000)).toBe(0);
  });

  it("follows a fresh server reading instead of local time", () => {
    // Locally 300 s have passed since the first sync, but the server says only 200 have (a slept laptop).
    const first = { elapsedS: 0, at: 0 };
    expect(remainingSeconds(600, first, 300_000)).toBe(300);
    const resynced = { elapsedS: 200, at: 300_000 };
    expect(remainingSeconds(600, resynced, 300_000)).toBe(400);
    expect(remainingSeconds(600, resynced, 310_000)).toBe(390);
  });

  it("never counts backwards when `now` trails the sync", () => {
    expect(remainingSeconds(600, { elapsedS: 100, at: 5_000 }, 4_000)).toBe(500);
  });

  it("treats a negative elapsed reading as 0", () => {
    expect(remainingSeconds(600, { elapsedS: -30, at: 0 }, 0)).toBe(600);
  });

  it("is null for values that aren't usable numbers", () => {
    expect(remainingSeconds(Number.NaN, { elapsedS: 0, at: 0 }, 0)).toBeNull();
    expect(remainingSeconds(600, { elapsedS: Number.NaN, at: 0 }, 0)).toBeNull();
    expect(remainingSeconds(600, { elapsedS: 0, at: Number.POSITIVE_INFINITY }, 0)).toBeNull();
    expect(remainingSeconds(600, { elapsedS: 0, at: 0 }, Number.NaN)).toBeNull();
    expect(remainingSeconds(-60, { elapsedS: 0, at: 0 }, 0)).toBeNull();
  });
});

describe("formatClock", () => {
  it("shows minutes and seconds, or hours from an hour up", () => {
    expect(formatClock(512)).toBe("8:32");
    expect(formatClock(59)).toBe("0:59");
    expect(formatClock(3600)).toBe("1:00:00");
    expect(formatClock(3900)).toBe("1:05:00");
  });

  it("rounds up, so 0:00 means time is really up", () => {
    expect(formatClock(0.2)).toBe("0:01");
    expect(formatClock(59.01)).toBe("1:00");
    expect(formatClock(0)).toBe("0:00");
  });

  it("clamps negatives and rejects non-numbers", () => {
    expect(formatClock(-5)).toBe("0:00");
    expect(formatClock(Number.NaN)).toBe("–:––");
    expect(formatClock(Number.POSITIVE_INFINITY)).toBe("–:––");
  });
});
