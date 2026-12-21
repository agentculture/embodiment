import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Chat } from "./Chat";
import { REC, fetchOk, send } from "./chatTestSupport";

describe("Chat (pocketchat port: thread, citations, composer)", () => {
  const LIB = { source: "library", title: "Standup", date: "2026-03-04", start: null, end: null, section: "", link: "", text: "quoted words", item_id: "item-1", anchor: "a-7" };
  const NOID = { source: "pocket", title: "Old rec", date: "2026-01-01", start: 3, end: 9, section: "", link: "", text: "no id quote" };

  it("splits a merged [2, 3] into two working cite buttons (operator feedback 2026-10-24)", async () => {
    const LIB2 = { ...LIB, title: "Garden", item_id: "item-2", anchor: "a-2" };
    const LIB3 = { ...LIB, title: "Warehouse", item_id: "item-3", anchor: "a-3" };
    const fetchFn = fetchOk({ reply: "Both [1], and more [2, 3].", sources: [LIB, LIB2, LIB3] });
    const onOpenCitation = vi.fn();
    render(<Chat clientOptions={{ fetchFn }} onOpenCitation={onOpenCitation} />);
    await send("q");
    await userEvent.click(await screen.findByRole("button", { name: /Open source 2: Garden/ }));
    await userEvent.click(screen.getByRole("button", { name: /Open source 3: Warehouse/ }));
    expect(onOpenCitation.mock.calls).toEqual([["item-2", "a-2"], ["item-3", "a-3"]]);
    expect(screen.queryByText(/\[2, 3\]/)).toBeNull();
  });

  it("Speak sends the answer without its citation markers", async () => {
    const calls: string[] = [];
    const fetchFn = vi.fn(async (u: RequestInfo | URL, i?: RequestInit) => {
      if (String(u).endsWith("/speak")) {
        calls.push(String(i?.body));
        return { ok: false, status: 503, json: async () => ({ error: { code: "x" } }) } as Response;
      }
      return { ok: true, status: 200, json: async () => ({ reply: "It is there [1], twice [2, 3].", sources: [LIB, LIB, LIB] }) } as Response;
    });
    render(<Chat clientOptions={{ fetchFn }} />);
    await send("q");
    await userEvent.click(await screen.findByRole("button", { name: /speak this message/i }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(JSON.parse(calls[0]).text).toBe("It is there, twice.");
  });

  it("turns [n] markers into cite buttons that open the citation", async () => {
    const fetchFn = fetchOk({ reply: "We shipped [1] and maybe [2] but not [9].", sources: [LIB, NOID] });
    const onOpenCitation = vi.fn();
    render(<Chat clientOptions={{ fetchFn }} onOpenCitation={onOpenCitation} />);
    await send("q");
    const cite1 = await screen.findByRole("button", { name: /Open source 1: Standup/ });
    expect(cite1).toHaveTextContent("1");
    await userEvent.click(cite1);
    expect(onOpenCitation).toHaveBeenCalledWith("item-1", "a-7");
    // a source without item_id: marker is a cite, but opening is a no-op
    await userEvent.click(screen.getByRole("button", { name: /Open source 2: Old rec/ }));
    expect(onOpenCitation).toHaveBeenCalledTimes(1);
    // an unknown marker stays plain text
    expect(screen.getByText(/but not \[9\]/)).toBeInTheDocument();
  });

  it("clicking a source in the list opens it; the quote is a dir=auto text node", async () => {
    const fetchFn = fetchOk({ reply: "see [1]", sources: [LIB] });
    const onOpenCitation = vi.fn();
    render(<Chat clientOptions={{ fetchFn }} onOpenCitation={onOpenCitation} />);
    await send("q");
    const quote = await screen.findByText("quoted words");
    expect(quote).toHaveAttribute("dir", "auto");
    await userEvent.click(quote);
    expect(onOpenCitation).toHaveBeenCalledWith("item-1", "a-7");
    // A library source is labelled by its title; the kind badge carries the rest.
    expect(screen.getByText("Standup", { selector: ".source-label" })).toHaveAttribute("dir", "auto");
  });

  it("question text carries dir=auto and markup stays text", async () => {
    const fetchFn = fetchOk({ reply: "r", sources: [] });
    const { container } = render(<Chat clientOptions={{ fetchFn }} />);
    await send("שלום <i>x</i>");
    expect(await screen.findByText(/שלום <i>x<\/i>/)).toHaveAttribute("dir", "rtl");
    expect(container.querySelector("i")).toBeNull();
  });

  it("Enter sends, Shift+Enter inserts a newline", async () => {
    const fetchFn = fetchOk({ reply: "ok", sources: [] });
    render(<Chat clientOptions={{ fetchFn }} />);
    const box = screen.getByLabelText("message");
    await userEvent.type(box, "line1{Shift>}{Enter}{/Shift}line2");
    expect(fetchFn).not.toHaveBeenCalled();
    expect((box as HTMLTextAreaElement).value).toBe("line1\nline2");
    await userEvent.type(box, "{Enter}");
    await screen.findByText(/ok/);
    expect(JSON.parse(String(fetchFn.mock.calls[0][1]?.body)).message).toBe("line1\nline2");
    expect((box as HTMLTextAreaElement).value).toBe("");
  });

  it("the composer holds the input and the audio controls", () => {
    render(<Chat />);
    const composer = screen.getByRole("form", { name: "composer" });
    expect(composer).toContainElement(screen.getByLabelText("message"));
    expect(composer).toContainElement(screen.getByRole("button", { name: "Record" }));
    expect(composer).toContainElement(screen.getByLabelText(/upload audio/i));
    // Upload sits beside the input box, not in it
    expect(composer.querySelector(".dock")).not.toContainElement(screen.getByLabelText(/upload audio/i));
  });

  function mockMotion(reduce: boolean) {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: reduce && q.includes("reduce"), media: q, addEventListener() {}, removeEventListener() {} }));
  }

  it("reveals the answer word by word unless prefers-reduced-motion", async () => {
    mockMotion(false);
    const fetchFn = fetchOk({ reply: "one two three", sources: [] });
    const { container, unmount } = render(<Chat clientOptions={{ fetchFn }} />);
    await send("q");
    await screen.findByText("three");
    expect(container.querySelectorAll(".chat__word")).toHaveLength(3);
    unmount();
    mockMotion(true);
    const r2 = render(<Chat clientOptions={{ fetchFn }} />);
    await send("q");
    await screen.findByText(/one two three/);
    expect(r2.container.querySelectorAll(".chat__word")).toHaveLength(0);
    vi.unstubAllGlobals();
  });
});

describe("Chat: an answer can carry a Read aloud card (embodiment#107 t4 AC4)", () => {
  const LIB = { source: "library", kind: "book", title: "A synthetic book", date: "", start: null, end: null, section: "Chapter one", link: "", text: "passage", item_id: "syn-9" };

  it("an answer citing a library item offers to read it aloud here", async () => {
    const onReadAloud = vi.fn();
    render(<Chat clientOptions={{ fetchFn: fetchOk({ reply: "It is in chapter one.", sources: [REC, LIB] }) }} onReadAloud={onReadAloud} />);
    await send("read me chapter one");
    const card = await screen.findByRole("group", { name: "Read aloud" });
    expect(screen.getAllByText("A synthetic book").some((n) => n.closest(".read-card") && n.getAttribute("dir") === "auto")).toBe(true);
    const btn = screen.getByRole("button", { name: /Read aloud on this (phone|laptop)/ });
    expect(card.contains(btn)).toBe(true);
    await userEvent.click(btn);
    expect(onReadAloud).toHaveBeenCalledWith("syn-9");
  });

  it("no card without a library source", async () => {
    render(<Chat clientOptions={{ fetchFn: fetchOk({ reply: "From a recording.", sources: [REC] }) }} onReadAloud={() => {}} />);
    await send("what was said");
    await screen.findByText(/From a recording/);
    expect(screen.queryByRole("group", { name: "Read aloud" })).toBeNull();
  });
});
