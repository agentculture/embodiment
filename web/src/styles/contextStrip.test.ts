// The still strip's layout and stillness in the stylesheet (D5 t23; c69, h52, h54). jsdom does
// not lay out or scroll, so the scroll itself is checked in a browser (the task's report); here
// the rules that make it so are pinned.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const CSS = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "app.css"), "utf8").replace(
  /\/\*[\s\S]*?\*\//g,
  "",
);

/** Every declaration block whose selector list includes *selector* exactly, joined. */
function rulesFor(css: string, selector: string): string {
  const out: string[] = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(css))) {
    if (m[1].split(",").some((s) => s.trim() === selector)) out.push(m[2]);
  }
  return out.join(";");
}

/** The bodies of every `@media` block whose prelude matches. */
function mediaBlocks(css: string, prelude: RegExp): string {
  const out: string[] = [];
  const re = /@media\s*([^{]+)\{/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(css))) {
    if (!prelude.test(m[1])) continue;
    let depth = 1;
    let j = re.lastIndex;
    while (j < css.length && depth > 0) {
      if (css[j] === "{") depth += 1;
      else if (css[j] === "}") depth -= 1;
      j += 1;
    }
    out.push(css.slice(re.lastIndex, j - 1));
  }
  return out.join("\n");
}

const STRIP_SELECTORS = [
  ".ws-head",
  '.ws-head[data-strip="on"]',
  ".context-strip",
  ".context-strip__band",
  ".context-strip__dots",
  ".context-strip__fold",
  ".context-strip__fold:hover",
  ".context-strip__fold:focus-visible",
];

describe("the strip stays at the top and the input at the bottom; only the history scrolls", () => {
  it("off, the head is display: contents (no space kept, nothing changes)", () => {
    expect(rulesFor(CSS, ".ws-head")).toMatch(/display:\s*contents/);
  });

  it("on, the head holding the bar and the strip is sticky at the top", () => {
    const head = rulesFor(CSS, '.ws-head[data-strip="on"]');
    expect(head).toMatch(/position:\s*sticky/);
    expect(head).toMatch(/inset-block-start:\s*0/);
    expect(head).toMatch(/background:\s*var\(--paper\)/);
  });

  it("the dock stays sticky at the bottom of the same scroller", () => {
    expect(rulesFor(CSS, ".dock-wrap")).toMatch(/position:\s*sticky/);
    expect(rulesFor(CSS, ".dock-wrap")).toMatch(/inset-block-end:\s*0/);
    expect(rulesFor(CSS, ".ws-center")).toMatch(/overflow-y:\s*auto/);
  });

  it("is 112 px tall on a desktop and 64 px on a phone (the design)", () => {
    expect(rulesFor(CSS, ".context-strip__dots")).toMatch(/--tumbler-still-height:\s*112px/);
    const phone = mediaBlocks(CSS, /max-width:\s*860px/);
    expect(rulesFor(phone, ".context-strip__dots")).toMatch(/--tumbler-still-height:\s*64px/);
  });
});

describe("the strip takes no pointer and does not move", () => {
  it("the dots take no pointer", () => {
    expect(rulesFor(CSS, ".context-strip__dots")).toMatch(/pointer-events:\s*none/);
  });

  it("no strip rule animates or transitions", () => {
    for (const selector of STRIP_SELECTORS) {
      expect(rulesFor(CSS, selector), selector).not.toMatch(/animation|transition/);
    }
  });

  it("nothing of the strip is in the motion-allowed block", () => {
    const motion = mediaBlocks(CSS, /prefers-reduced-motion:\s*no-preference/);
    expect(motion).not.toMatch(/context-strip|ws-head/);
  });
});

describe("colour stays in the dots", () => {
  it("the tone's ends are tokens, set for light and both dark themes", () => {
    expect(CSS.match(/--still-cool:\s*#[0-9a-f]{6}/gi)).toHaveLength(3);
    expect(CSS.match(/--still-warm:\s*#[0-9a-f]{6}/gi)).toHaveLength(3);
    const dots = rulesFor(CSS, ".context-strip__dots");
    expect(dots).toMatch(/--tumbler-still-cool:\s*var\(--still-cool\)/);
    expect(dots).toMatch(/--tumbler-still-warm:\s*var\(--still-warm\)/);
    expect(dots).toMatch(/--tumbler-accent:\s*var\(--cobalt\)/);
  });
});
