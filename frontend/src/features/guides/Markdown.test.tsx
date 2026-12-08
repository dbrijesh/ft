import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { Markdown, headings } from "./Markdown";

const html = (md: string) => renderToStaticMarkup(<MemoryRouter><Markdown text={md} /></MemoryRouter>);

describe("guide markdown", () => {
  it("renders headings, lists, code and tables", () => {
    const out = html("## Step one\n\n1. Install\n2. Run:\n\n   ```\n   thub send x.csv\n   ```\n\n| A | B |\n|---|---|\n| `x` | **y** |\n\n- [ ] check");
    expect(out).toContain('<h2 id="step-one"');
    expect(out).toContain("<ol");
    expect(out).toContain("thub send x.csv");
    expect(out).toContain("<table");
    expect(out).toContain("<strong>y</strong>");
    expect(out).toContain('type="checkbox"');
  });
  it("never passes raw HTML through", () => {
    const out = html("Hello <script>alert(1)</script> [x](javascript:alert(1))");
    expect(out).not.toContain("<script>");
    expect(out).not.toContain("javascript:");
  });
  it("lists second-level headings for the contents", () => {
    expect(headings("## A\n### B\n```\n## not\n```\n## C").map((h) => h.text)).toEqual(["A", "B", "C"]);
  });
});
