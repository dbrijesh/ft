import { describe, expect, it } from "vitest";
import { bytes, date, humanize, money, parseServer, toMinor, tone } from "./format";
import { ApiError } from "./api/client";

describe("money", () => {
  it("formats minor units with grouping and currency", () => {
    expect(money(123456789)).toBe("1,234,567.89 USD");
    expect(money(5, "EUR")).toBe("0.05 EUR");
    expect(money(-2500)).toBe("-25.00 USD");
    expect(money(2500, "USD", { sign: true })).toBe("+25.00 USD");
  });
  it("returns an empty string for missing values", () => {
    expect(money(null)).toBe("");
    expect(money(undefined)).toBe("");
  });
});

describe("toMinor", () => {
  it("parses typed amounts", () => {
    expect(toMinor("1,250.50")).toBe(125050);
    expect(toMinor("$12")).toBe(1200);
    expect(toMinor("0.1")).toBe(10);
    expect(toMinor("19.99")).toBe(1999);
  });
  it("rejects bad input and more than two decimals", () => {
    expect(toMinor("abc")).toBeNull();
    expect(toMinor("1.234")).toBeNull();
    expect(toMinor("")).toBeNull();
  });
});

describe("dates", () => {
  it("treats a plain date as a local calendar date", () => {
    expect(date("2027-02-10")).toBe("10 Feb 2027");
  });
  it("treats naive server datetimes as UTC", () => {
    expect(parseServer("2027-02-10T12:00:00")!.toISOString()).toBe("2027-02-10T12:00:00.000Z");
    expect(parseServer("2027-02-10T12:00:00Z")!.toISOString()).toBe("2027-02-10T12:00:00.000Z");
  });
});

describe("text helpers", () => {
  it("humanizes codes in sentence case", () => {
    expect(humanize("pending_approval")).toBe("Pending approval");
    expect(humanize("mapping.profile")).toBe("Mapping profile");
  });
  it("formats sizes", () => {
    expect(bytes(512)).toBe("512 B");
    expect(bytes(2048)).toBe("2.0 KB");
    expect(bytes(5 * 1048576)).toBe("5.0 MB");
  });
  it("maps statuses to the design tones", () => {
    expect(tone("completed")).toBe("ok");
    expect(tone("PENDING_APPROVAL")).toBe("warn");
    expect(tone("returned")).toBe("bad");
    expect(tone("queued")).toBe("info");
    expect(tone("something_unknown")).toBe("neutral");
  });
});

describe("ApiError", () => {
  it("reads the standard error envelope", () => {
    const e = new ApiError(409, { error: { code: "possible_duplicate", message: "Looks like a duplicate.", field_errors: [{ field: "amount_minor", message: "Check" }], correlation_id: "abc", warnings: [1] } });
    expect(e.status).toBe(409);
    expect(e.code).toBe("possible_duplicate");
    expect(e.message).toBe("Looks like a duplicate.");
    expect(e.fieldErrors).toHaveLength(1);
    expect(e.correlationId).toBe("abc");
    expect(e.extra).toEqual({ warnings: [1] });
  });
  it("falls back when the body is not an envelope", () => {
    const e = new ApiError(502, null);
    expect(e.code).toBe("error");
    expect(e.message).toBe("Request failed (502).");
  });
});
