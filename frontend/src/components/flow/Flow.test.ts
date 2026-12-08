import { describe, expect, it } from "vitest";
import { edgeStyle, layoutElk, statusColor } from "./Flow";
import { fromRf, inputCount, toRf } from "@/features/mapping/Canvas";

describe("shared canvas style", () => {
  it("colours edges grey by default, green when complete, red when failed, and animates in-flight paths", () => {
    expect(edgeStyle().style.stroke).toBe("#9aa5b1");
    expect(edgeStyle("pending").animated).toBe(false);
    expect(edgeStyle("done").style.stroke).toBe("#54B848");
    expect(edgeStyle("failed").style.stroke).toBe("#b3261e");
    expect(edgeStyle("in_flight").animated).toBe(true);
  });
  it("falls back to the waiting colour for unknown statuses", () => {
    expect(statusColor("something_new")).toBe(statusColor("pending"));
    expect(statusColor("done")).toBe("#54B848");
  });
  it("lays out left to right with elk and ignores edges to missing nodes", async () => {
    const pos = await layoutElk([{ id: "a" }, { id: "b" }, { id: "c" }], [{ source: "a", target: "b" }, { source: "b", target: "c" }, { source: "a", target: "zz" }]);
    expect(Object.keys(pos).sort()).toEqual(["a", "b", "c"]);
    expect(pos.a.x).toBeLessThan(pos.b.x);
    expect(pos.b.x).toBeLessThan(pos.c.x);
  });
});

describe("mapping canvas", () => {
  it("counts expression inputs from $inN, keeping one spare handle", () => {
    expect(inputCount("expression", { expr: "" })).toBe(1);
    expect(inputCount("expression", { expr: "concat($in0, $in1)" })).toBe(3);
    expect(inputCount("format", { args: [{ input: 0 }, { literal: "' '" }] })).toBe(1);
    expect(inputCount("combine", { args: [{ input: 0 }, { input: 1 }] })).toBe(2);
  });
  it("round-trips the server graph and drops view-only data", () => {
    const g = {
      nodes: [{ id: "source", type: "source", position: { x: 0, y: 0 }, data: { columns: ["Name"] } },
        { id: "n1", type: "format", position: { x: 300, y: 0 }, data: { fn: "trim", args: [{ input: 0 }], kwargs: {} } },
        { id: "target", type: "target", position: { x: 600, y: 0 }, data: { format: "canonical_payment", order: ["beneficiary.name"] } }],
      edges: [{ id: "e1", source: "source", sourceHandle: "col:Name", target: "n1", targetHandle: "in0" },
        { id: "e2", source: "n1", sourceHandle: "out", target: "target", targetHandle: "field:beneficiary.name" }],
    };
    const rf = toRf(g);
    expect(rf.nodes.find((n) => n.id === "source")?.deletable).toBe(false);
    rf.nodes[1].data = { ...rf.nodes[1].data, live: { out: "X" } };
    const back = fromRf(rf.nodes, rf.edges);
    expect(back.nodes[1].data).toEqual({ fn: "trim", args: [{ input: 0 }], kwargs: {} });
    expect(back.edges).toEqual(g.edges);
  });
});
