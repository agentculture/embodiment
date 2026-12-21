import { act, fireEvent, screen, } from "@testing-library/react";
import { describe, expect, it, } from "vitest";

import { renderApp } from "./appTestSupport";

describe("App — personas and models (gwen-pm t16)", () => {
  const personasBody = {
    personas: [
      { id: "gwen", name: "Gwen", language: "he", length: "unset", allow_formatting: false, translate_via: null, mesh_enabled: false, text: "", default_role: "senses" },
    ],
    builtin_id: "gwen",
  };
  const modelsBody = {
    roles: [
      { role: "senses", model: "Gemma", ready: true, host: "spark", voice: "measured", voice_p90_s: 1.1 },
      { role: "worker", model: "Bolt", ready: true, host: "spark", voice: "unmeasured", voice_p90_s: null },
    ],
    stale: false, age_s: 3, conversation_role: "senses",
  };

  it("the dock row switches the model and the next question carries it; the Personas tab opens", async () => {
    const chats: Record<string, unknown>[] = [];
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      if (u.endsWith("/api/personas")) return new Response(JSON.stringify(personasBody), { status: 200 });
      if (u.endsWith("/api/models")) return new Response(JSON.stringify(modelsBody), { status: 200 });
      if (u.endsWith("/api/chat")) {
        chats.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ reply: "answer", sources: [], turn_serial: 1 }), { status: 200 });
      }
      if (u.endsWith("/api/conversations")) return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    const modelBtn = await screen.findByRole("button", { name: /Model/ });
    await act(async () => {
      fireEvent.click(modelBtn);
    });
    await act(async () => {
      fireEvent.click(await screen.findByRole("option", { name: /worker/ }));
    });
    fireEvent.change(screen.getByLabelText("message"), { target: { value: "hi" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    expect(await screen.findByText("answer")).toBeInTheDocument();
    expect(chats[0]).toMatchObject({ message: "hi", model: "worker" });
    await act(async () => {
      fireEvent.click(screen.getByRole("link", { name: "Personas" }));
    });
    expect(await screen.findByRole("heading", { name: "Personas", level: 1 })).toBeInTheDocument();
    expect(await screen.findByRole("navigation", { name: "Personas" })).toBeInTheDocument();
  });

  it("a reload restores the live conversation's chosen model and language", async () => {
    window.location.hash = ""; // the test before leaves the Personas tab open
    const chats: Record<string, unknown>[] = [];
    const live = { ...modelsBody, conversation: { persona: "gwen", model: "worker", language: "en" } };
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      if (u.endsWith("/api/personas")) return new Response(JSON.stringify(personasBody), { status: 200 });
      if (u.endsWith("/api/models")) return new Response(JSON.stringify(live), { status: 200 });
      if (u.endsWith("/api/chat")) {
        chats.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ reply: "answer", sources: [], turn_serial: 1 }), { status: 200 });
      }
      if (u.endsWith("/api/conversations")) return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    expect(await screen.findByRole("button", { name: /Model\s+worker/ })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("message"), { target: { value: "hi" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    expect(await screen.findByText("answer")).toBeInTheDocument();
    expect(chats[0]).toMatchObject({ message: "hi", model: "worker", language: "en" });
  });
});

describe("App — what a reload restores (review #2 of #122)", () => {
  const personasBody = {
    personas: [
      { id: "gwen", name: "Gwen", language: "he", length: "unset", allow_formatting: false, translate_via: null, mesh_enabled: false, text: "", default_role: "senses" },
    ],
    builtin_id: "gwen",
  };
  const rolesBody = (conversation: Record<string, unknown>) => ({
    roles: [{ role: "senses", model: "Gemma", ready: true, host: "spark", voice: "measured", voice_p90_s: 1.1 }],
    stale: false, age_s: 3, conversation_role: "senses", conversation,
  });
  function serve(models: unknown, chats: Record<string, unknown>[]) {
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      if (u.endsWith("/api/personas")) return new Response(JSON.stringify(personasBody), { status: 200 });
      if (u.endsWith("/api/models")) return new Response(JSON.stringify(models), { status: 200 });
      if (u.endsWith("/api/conversation/new")) return new Response(JSON.stringify({ ok: true }), { status: 200 });
      if (u.endsWith("/api/chat")) {
        chats.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ reply: "answer", sources: [], turn_serial: 1 }), { status: 200 });
      }
      if (u.endsWith("/api/conversations")) return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
  }
  async function ask(text: string) {
    fireEvent.change(screen.getByLabelText("message"), { target: { value: text } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
  }

  it("a restored model lobes no longer serves ready is not sent", async () => {
    window.location.hash = "";
    const chats: Record<string, unknown>[] = [];
    serve(rolesBody({ persona: null, model: "worker", language: "en" }), chats);
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    await screen.findByRole("button", { name: /Language\s+English/ });
    await ask("hi");
    await screen.findByText("answer");
    expect(chats[0]).toMatchObject({ language: "en" });
    expect(chats[0]).not.toHaveProperty("model");
    expect(chats[0]).not.toHaveProperty("persona");
  });

  it("New conversation drops what the reload restored", async () => {
    window.location.hash = "";
    const chats: Record<string, unknown>[] = [];
    serve(rolesBody({ persona: null, model: null, language: "en" }), chats);
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    await screen.findByRole("button", { name: /Language\s+English/ });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "New conversation", hidden: true })[0]);
    });
    await ask("fresh");
    await screen.findByText("answer");
    expect(chats[0]).not.toHaveProperty("language");
  });
});

describe("App — mesh cards on a typed-only page (t19 live run)", () => {
  it("an ask and its answer show while the voice transcript is empty, outside the voice section", () => {
    const source = renderApp(undefined, { drawer: false });
    const mesh = (seq: number, data: Record<string, unknown>) => ({
      v: 1, kind: "mesh", ts: "2026-11-01T17:33:41.000Z", seq, source: "app://embodiment",
      data: { conversation_id: "c1", at: 100 + seq, ...data },
    });
    act(() => {
      source.open();
      source.emit("mesh", mesh(1, { event: "ask_posted", ask_id: "a1", channel: "#general", text: "To spark-culture: which version?" }));
      source.emit("mesh", mesh(2, { event: "answer_arrived", ask_id: "a1", nick: "spark-associate", channel: "#general", text: "9.14", rule: "judged" }));
    });
    const answer = screen.getByText("Answer from Culture chat");
    expect(answer.closest(".thread--voice")).toBeNull();
    expect(answer.closest(".thread--mesh")).not.toBeNull();
    expect(document.querySelector(".thread--voice .transcript__empty")).not.toBeNull();
  });
});
