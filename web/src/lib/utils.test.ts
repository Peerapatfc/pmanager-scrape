import { describe, expect, it } from "vitest";

import { deadlineDate, gameTime } from "./utils";

describe("gameTime", () => {
  it("writes an instant the way deadlines are stored, in winter and summer time", () => {
    expect(gameTime(new Date("2026-12-31T07:54:42Z"))).toBe("2026-12-31 07:54:42");
    expect(gameTime(new Date("2026-07-01T23:30:00Z"))).toBe("2026-07-02 00:30:00");
  });

  it("is the inverse of deadlineDate", () => {
    expect(gameTime(deadlineDate("2026-07-02 00:30:00")!)).toBe("2026-07-02 00:30:00");
  });
});
