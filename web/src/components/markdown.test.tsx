import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { Markdown } from "@/components/Markdown";

/**
 * The renderer contract, asserted on static markup: what a viewer can *receive*, not
 * what a user can click (see `capabilities.test.tsx` for why no jsdom is needed).
 * The security half of these cases is the load-bearing one — model output is untrusted
 * input (§8.5), and "react-markdown drops raw HTML" is a dependency behaviour we own
 * the regression of, not assume.
 */

describe("Markdown", () => {
  it("renders headings, emphasis, and lists as markup", () => {
    const html = renderToStaticMarkup(
      <Markdown text={"# Title\n\nsome **bold** words\n\n- one\n- two\n"} />,
    );
    expect(html).toContain("<h1>Title</h1>");
    expect(html).toContain("<strong>bold</strong>");
    expect(html).toMatch(/<ul>[\s\S]*<li>one<\/li>[\s\S]*<\/ul>/);
  });

  it("renders a fenced block through CodeBlock with the copy affordance", () => {
    const html = renderToStaticMarkup(
      <Markdown text={"before\n\n```python\nprint('hi')\n```\n\nafter"} />,
    );
    expect(html).toContain("<pre");
    expect(html).toContain('<code class="language-python">');
    expect(html).toContain("print(&#x27;hi&#x27;)");
    expect(html).toContain("copy");
    expect(html).toContain("<p>before</p>");
    expect(html).toContain("<p>after</p>");
  });

  it("names the fence's language in the header strip", () => {
    const html = renderToStaticMarkup(
      <Markdown text={"```bash\nls -a\n```"} />,
    );
    expect(html).toContain(">bash</span>");
    // The word is the fence's own, lowercased and otherwise untouched: no alias table, and
    // no normalization a model could disagree with.
    const mixed = renderToStaticMarkup(
      <Markdown text={"```Python\nx = 1\n```"} />,
    );
    expect(mixed).toContain(">python</span>");
    expect(mixed).not.toContain(">Python</span>");
  });

  it("labels an unlabelled fence as code rather than nothing", () => {
    const html = renderToStaticMarkup(<Markdown text={"```\nplain\n```"} />);
    expect(html).toContain(">code</span>");
  });

  it("is light, with the header one shade deeper than the body", () => {
    // The palette assertion is on the class names, because that is all static markup can
    // see — and it is what a regression to the old dark block would trip on.
    const html = renderToStaticMarkup(<Markdown text={"```sh\nls\n```"} />);
    expect(html).toContain("bg-stone-100");
    expect(html).toContain("bg-stone-200");
    expect(html).not.toContain("bg-stone-900");
    expect(html).not.toContain("text-stone-100");
  });

  it("styles inline code apart from fenced code", () => {
    const html = renderToStaticMarkup(<Markdown text="use `rg` here" />);
    expect(html).toContain("<code>rg</code>");
    expect(html).not.toContain("<pre>");
  });

  it("renders gfm tables and strikethrough (why remark-gfm is a dependency)", () => {
    const html = renderToStaticMarkup(
      <Markdown
        text={"| a | b |\n| - | - |\n| 1 | 2 |\n\ndeleted ~~gone~~\n"}
      />,
    );
    expect(html).toContain("<table>");
    expect(html).toContain("<th>a</th>");
    expect(html).toContain("<td>1</td>");
    expect(html).toContain("<del>gone</del>");
  });

  it("does not execute model-authored HTML", () => {
    const html = renderToStaticMarkup(
      <Markdown
        text={
          "<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n<div onclick=steal()>t</div>"
        }
      />,
    );
    // The default pipeline escapes raw HTML into visible text rather than dropping it:
    // nothing executable is emitted, and the user sees what the model actually wrote.
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/<img[^>]*\sonerror/i);
    expect(html).not.toMatch(/<div[^>]*\sonclick/i);
  });

  it("neutralises javascript: hrefs and forces safe link attributes", () => {
    const evil = renderToStaticMarkup(
      <Markdown text={"[click](javascript:alert(1))"} />,
    );
    expect(evil).not.toContain("javascript:");
    const fine = renderToStaticMarkup(
      <Markdown text={"[site](https://example.com)"} />,
    );
    expect(fine).toContain('rel="noopener noreferrer nofollow"');
    expect(fine).toContain('target="_blank"');
  });

  it("survives partial markdown mid-stream (the caret case)", () => {
    // A delta-cut fence is legal input for every render between frames; it must not
    // throw and must not swallow the text the user already got.
    const html = renderToStaticMarkup(
      <Markdown text={"Here you go:\n\n```js\nconst x = 1"} />,
    );
    expect(html).toContain("Here you go:");
    expect(html).toContain("const x = 1");
  });
});
