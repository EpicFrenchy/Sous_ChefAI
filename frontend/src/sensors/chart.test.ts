import { describe, expect, it } from "vitest";
import { Series, fmt } from "./chart";

describe("Series", () => {
  it("keeps only the time window", () => {
    const s = new Series(10);
    for (let t = 0; t <= 30; t++) s.push(t, t * 2);
    expect(s.t[0]).toBe(20);
    expect(s.range()).toEqual([40, 60]);
  });
  it("ignores gaps in the range", () => {
    const s = new Series(10);
    s.push(0, null);
    expect(s.range()).toBeNull();
    s.push(1, 5);
    expect(s.range()).toEqual([5, 5]);
  });
  it("formats", () => {
    expect(fmt(null)).toBe("–");
    expect(fmt(1.234, 2)).toBe("1.23");
  });
});
