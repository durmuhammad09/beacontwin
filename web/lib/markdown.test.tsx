import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { isSafeHref, renderMarkdown, slugify } from "./markdown";

const html = (src: string) => renderToStaticMarkup(<>{renderMarkdown(src).content}</>);

describe("markdown renderer", () => {
  it("renders headings with ids and reports them for a table of contents", () => {
    const { content, headings } = renderMarkdown("# Title\n\n## 1. Who we are\n\n### Sub **bold**\n\n#### Deep\n\n## 1. Who we are");
    const out = renderToStaticMarkup(<>{content}</>);
    expect(out).toContain('<h1 id="title">Title</h1>');
    expect(out).toContain('<h2 id="1-who-we-are">1. Who we are</h2>');
    expect(out).toContain('<h2 id="1-who-we-are-2">');
    expect(out).toContain('<h3 id="sub-bold">Sub <strong>bold</strong></h3>');
    expect(out).toContain('<h4 id="deep">Deep</h4>');
    expect(headings.filter((h) => h.level === 2)).toHaveLength(2);
    expect(slugify("!!!")).toBe("section");
  });

  it("renders paragraphs (joining wrapped lines), bold, italic and inline code", () => {
    expect(html("one\ntwo **b** and *i* and `c*d`\n\nnext")).toBe("<p>one two <strong>b</strong> and <em>i</em> and <code>c*d</code></p><p>next</p>");
  });

  it("renders safe links and leaves unsafe schemes as plain text", () => {
    expect(html("[a](https://x.test/p) [m](mailto:a@b.test) [r](/pk) [h](#top)")).toBe(
      '<p><a href="https://x.test/p" target="_blank" rel="noopener noreferrer">a</a> <a href="mailto:a@b.test">m</a> <a href="/pk">r</a> <a href="#top">h</a></p>',
    );
    for (const bad of ["javascript:alert", "JaVaScRiPt:alert", "data:text/html,x", "//evil.test", "vbscript:x"]) {
      const out = html(`[click](${bad})`);
      expect(out).toBe("<p>click</p>");
      expect(isSafeHref(bad)).toBe(false);
    }
  });

  it("renders unordered, ordered and nested lists", () => {
    expect(html("- a\n- b\n  - b1\n  - b2\n- c")).toBe("<ul><li>a</li><li>b<ul><li>b1</li><li>b2</li></ul></li><li>c</li></ul>");
    expect(html("1. one\n2. two\n   wrapped")).toBe("<ol><li>one</li><li>two wrapped</li></ol>");
  });

  it("renders tables and horizontal rules", () => {
    const out = html("| A | B |\n|---|---|\n| 1 | **2** |\n| 3 |\n\n---\n\nafter");
    expect(out).toContain("<th>A</th><th>B</th>");
    expect(out).toContain("<td>1</td><td><strong>2</strong></td>");
    expect(out).toContain("<td>3</td><td></td>");
    expect(out).toContain("<hr/><p>after</p>");
  });

  it("never renders raw HTML from the source", () => {
    const out = html('<script>alert(1)</script>\n\n<img src=x onerror=alert(1)> **ok** [<b>x</b>](https://a.test)');
    expect(out).not.toContain("<script");
    expect(out).not.toContain("<img");
    expect(out).not.toContain("<b>");
    expect(out).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(out).toContain("&lt;img src=x onerror=alert(1)&gt;");
  });

  it("renders the real legal documents, and the served copies match docs/legal", () => {
    for (const file of ["terms-of-service.md", "privacy-policy.md"]) {
      const served = readFileSync(resolve(process.cwd(), "content/legal", file), "utf8");
      expect(served).toBe(readFileSync(resolve(process.cwd(), "../docs/legal", file), "utf8"));
      expect(served).not.toMatch(/\[[^\]]*\](?!\()/); // no leftover placeholders
      const { headings } = renderMarkdown(served);
      expect(headings.filter((h) => h.level === 2).length).toBeGreaterThan(10);
    }
  });
});
