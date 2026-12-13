import { describe, expect, it } from "vitest";
import { inlineDir, listDir, parseBlocks, parseInline, textDir } from "./markdown";

describe("parseInline", () => {
  it("parses bold, italic, code and plain text", () => {
    expect(parseInline("a **b** *c* _d_ `e`")).toEqual([
      { k: "text", text: "a " },
      { k: "strong", c: [{ k: "text", text: "b" }] },
      { k: "text", text: " " },
      { k: "em", c: [{ k: "text", text: "c" }] },
      { k: "text", text: " " },
      { k: "em", c: [{ k: "text", text: "d" }] },
      { k: "text", text: " " },
      { k: "code", text: "e" },
    ]);
  });
  it("leaves unmatched markers and snake_case literal", () => {
    expect(parseInline("a * b and snake_case_name **open")).toEqual([
      { k: "text", text: "a * b and snake_case_name **open" },
    ]);
  });
  it("renders a link as plain text with its url", () => {
    expect(parseInline("see [docs](https://x.test/a)")).toEqual([
      { k: "text", text: "see docs (https://x.test/a)" },
    ]);
  });
  it("keeps HTML as literal text", () => {
    expect(parseInline("<img src=x onerror=alert(1)>")).toEqual([
      { k: "text", text: "<img src=x onerror=alert(1)>" },
    ]);
  });
});

describe("parseBlocks", () => {
  it("splits paragraphs on blank lines and keeps single newlines as breaks", () => {
    const b = parseBlocks("one\ntwo\n\nthree");
    expect(b).toHaveLength(2);
    expect(b[0]).toEqual({
      type: "p",
      inline: [{ k: "text", text: "one" }, { k: "br" }, { k: "text", text: "two" }],
    });
  });
  it("parses the '*   ' spaced unordered list", () => {
    const b = parseBlocks("*   **Jetson Optimization:** fast\n*   second\n- third\n+ fourth");
    expect(b).toHaveLength(1);
    const l = b[0];
    expect(l.type).toBe("list");
    if (l.type === "list") {
      expect(l.ordered).toBe(false);
      expect(l.items).toHaveLength(4);
      expect(l.items[0].inline[0]).toEqual({ k: "strong", c: [{ k: "text", text: "Jetson Optimization:" }] });
    }
  });
  it("parses ordered lists and one level of nesting", () => {
    const b = parseBlocks("1. a\n   - x\n   - y\n2. b");
    expect(b).toHaveLength(1);
    const l = b[0];
    if (l.type !== "list") throw new Error("list");
    expect(l.ordered).toBe(true);
    expect(l.items).toHaveLength(2);
    expect(l.items[0].children?.ordered).toBe(false);
    expect(l.items[0].children?.items).toHaveLength(2);
  });
  it("parses headings, capped at level 3", () => {
    expect(parseBlocks("# A\n#### B")).toEqual([
      { type: "h", level: 1, inline: [{ k: "text", text: "A" }] },
      { type: "h", level: 3, inline: [{ k: "text", text: "B" }] },
    ]);
  });
  it("parses fenced code verbatim, even unclosed", () => {
    expect(parseBlocks("```js\n**not bold**\n\n- no\n```")).toEqual([
      { type: "code", text: "**not bold**\n\n- no" },
    ]);
    expect(parseBlocks("```\nopen")).toEqual([{ type: "code", text: "open" }]);
  });
  it("does not treat **bold** at line start as a list", () => {
    expect(parseBlocks("**Hi** there")[0].type).toBe("p");
  });
});

describe("direction of a run of text", () => {
  it("takes the first strong character, left to right when there is none", () => {
    expect(textDir("שלום world")).toBe("rtl");
    expect(textDir("hello שלום")).toBe("ltr");
    expect(textDir("123 - שלום")).toBe("rtl");
    expect(textDir("123 ...")).toBe("ltr");
    expect(textDir("مرحبا")).toBe("rtl");
  });
  it("does not count Arabic-Indic digits or combining marks alone as right to left", () => {
    expect(textDir("\u0661\u0662\u0663 abc")).toBe("ltr");
    expect(textDir("\u06F1\u06F2 abc")).toBe("ltr");
    expect(textDir("\u05B0\u064E abc")).toBe("ltr");
    expect(textDir("\u0661\u0662 \u05E9\u05DC\u05D5\u05DD")).toBe("rtl");
  });
  it("takes the left and right marks as strong", () => {
    expect(textDir("\u200E\u05E9\u05DC\u05D5\u05DD")).toBe("ltr");
    expect(textDir("\u200Fabc")).toBe("rtl");
  });
  it("gives a list the direction of its content, nested items included", () => {
    const [he] = parseBlocks("- 1\n- שלום\n  - אחד");
    const [en] = parseBlocks("- one\n- שלום");
    const [num] = parseBlocks("1. שלום\n2. בסדר");
    expect(he.type === "list" && listDir(he)).toBe("rtl");
    expect(en.type === "list" && listDir(en)).toBe("ltr");
    expect(num.type === "list" && listDir(num)).toBe("rtl");
  });
  it("reads through bold, italic and code", () => {
    expect(inlineDir(parseInline("**שלום** now"))).toBe("rtl");
    expect(inlineDir(parseInline("`x` שלום"))).toBe("ltr");
  });
});
