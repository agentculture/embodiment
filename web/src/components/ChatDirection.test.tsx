import { describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Chat } from "./Chat";

const HEBREW_LISTS = "הנה רשימה:\n\n- ללמוד\n  - פרק ראשון\n- לקרוא\n\n1. להתחיל\n2. לסיים";
const MIXED = "פסקה בעברית\n\nAn English paragraph\n\n## כותרת";
const ENGLISH_LIST = "Plan:\n\n- read\n- write\n  - notes";

async function answer(reply: string) {
  const fetchFn = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ reply, sources: [] }) }) as Response);
  const view = render(<Chat secret="k" clientOptions={{ fetchFn }} />);
  await userEvent.type(screen.getByLabelText("message"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await screen.findAllByText(/./, { selector: ".answer p" });
  return view.container;
}
const dirs = (c: HTMLElement, sel: string) => [...c.querySelectorAll(sel)].map((e) => e.getAttribute("dir"));

describe("a reply's direction comes from its own content", () => {
  it("a Hebrew list and its nested list are right to left, items and numbers too", async () => {
    const c = await answer(HEBREW_LISTS);
    expect(dirs(c, ".answer__list")).toEqual(["rtl", "rtl", "rtl"]);
    expect(dirs(c, ".answer__list li")).toEqual(["rtl", "rtl", "rtl", "rtl", "rtl"]);
    expect(c.querySelector("ol.answer__list")).not.toBeNull();
  });

  it("an item with no letter of its own takes its list's direction", async () => {
    const c = await answer("הנה:\n\n- 2024\n  - שלום\n  - עולם");
    expect(dirs(c, ".answer__list")).toEqual(["rtl", "rtl"]);
    expect(dirs(c, ".answer__list li")).toEqual(["rtl", "rtl", "rtl"]);
  });

  it("an English list stays left to right, nested included", async () => {
    const c = await answer(ENGLISH_LIST);
    expect(dirs(c, ".answer__list")).toEqual(["ltr", "ltr"]);
  });

  it("a mixed reply sets each paragraph and heading by its own text", async () => {
    const c = await answer(MIXED);
    expect(dirs(c, ".answer__p")).toEqual(["rtl", "ltr"]);
    expect(dirs(c, ".answer__h")).toEqual(["rtl"]);
  });

  it("a question takes the direction of its text", async () => {
    const c = await answer("ok");
    expect(c.querySelector(".question")).toHaveAttribute("dir", "ltr");
  });
});

describe("the stylesheet lets a reply align by its own direction", () => {
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "../styles/app.css"), "utf8");
  it("a turn resets the match-parent alignment WebKit gives a list item", () => {
    expect(css).toMatch(/\.turn\s*\{[^}]*text-align:\s*start/);
  });
  it("a list item aligns to its start", () => {
    expect(css).toMatch(/\.answer__list li\s*\{[^}]*text-align:\s*start/);
  });
});
