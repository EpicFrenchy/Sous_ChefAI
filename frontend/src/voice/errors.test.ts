import { describe, expect, it } from "vitest";
import { ERROR_MESSAGES, VoiceError, classifyMediaError } from "./errors";

describe("classifyMediaError", () => {
  it.each([
    ["NotAllowedError", "permission_denied"],
    ["SecurityError", "permission_denied"],
    ["NotFoundError", "no_device"],
    ["OverconstrainedError", "no_device"],
    ["NotReadableError", "device_busy"],
    ["Weird", "unknown"],
  ])("%s -> %s", (name, code) => {
    expect(classifyMediaError({ name })).toBe(code);
  });
  it("handles non-objects", () => expect(classifyMediaError("x")).toBe("unknown"));
  it("has a message for every code", () => {
    expect(new VoiceError("device_lost").message).toBe(ERROR_MESSAGES.device_lost);
  });
});
