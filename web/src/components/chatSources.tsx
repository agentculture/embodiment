// chatSources.tsx
//
// The cited-source list, provenance text and the Read aloud card, moved out of Chat.tsx unchanged (the 400-line cap).

import { formatMmSs, type ChatSource } from "../api/chat";
import { kindInfo } from "../api/kinds";
import { deviceKind } from "./ReadAloud";

/** The library item an answer can offer to read aloud: its first cited library source. */
export function readableSource(sources: ChatSource[]): ChatSource | null {
  return sources.find((s) => s.source === "library" && !!s.item_id && s.kind !== "todo") ?? null;
}

/** The card under an answer that starts reading its cited item aloud here (mockup107, board 2). */
export function ReadCard({ source, onRead }: { source: ChatSource; onRead: (itemId: string) => void }) {
  const kind = sourceKind(source);
  const device = deviceKind();
  return (
    <div className="read-card" role="group" aria-label="Read aloud">
      <span className="cover" aria-hidden="true" style={{ ["--kind" as string]: kind.color }} />
      <b dir="auto">{source.title || "This item"}</b>
      <span dir="auto">{source.section || kind.label}</span>
      <button type="button" className="pill-btn pill-btn--go" onClick={() => onRead(source.item_id as string)}>
        Read aloud on this {device}
      </button>
    </div>
  );
}

/**
 * Provenance as plain text, branching on the daemon's `source` (never on the
 * shape of `start`): "pocket" is a recording, "newspaper" an issue, "room"
 * Gwen's own memory, "library" an item of the library; anything else gets a
 * neutral label.
 */
function provenance(s: ChatSource): string {
  const parts: string[] = [];
  switch (s.source) {
    case "pocket": {
      if (s.title) parts.push(s.title);
      if (s.date) parts.push(s.date);
      const range = [formatMmSs(s.start), formatMmSs(s.end)].filter(Boolean).join("-");
      if (range) parts.push(range);
      break;
    }
    case "newspaper":
      if (s.date) parts.push(s.date);
      if (s.section) parts.push(s.section);
      if (s.link) parts.push(s.link);
      if (parts.length === 0 && s.title) parts.push(s.title);
      break;
    case "library":
    case "conversation":
      // The kind badge and the date sit beside it; mixing a date into a Hebrew title garbles the bidi.
      parts.push(s.title || "library");
      break;
    case "web":
      // A page an item links to, read by fetch_source: its title, then where it is.
      parts.push(s.title || "web page");
      if (webLink(s)) parts.push(hostOf(webLink(s) as string));
      break;
    case "room":
      parts.push("Gwen's memory");
      if (s.date) parts.push(s.date);
      break;
    default:
      parts.push("source");
      if (s.title) parts.push(s.title);
      if (s.date) parts.push(s.date);
  }
  return parts.join(" | ");
}

function sourceKind(s: ChatSource): { label: string; color: string } {
  if (s.kind) {
    const k = kindInfo(s.kind);
    return { label: k.one, color: k.color };
  }
  if (s.source === "room") return { label: "Memory", color: "var(--k-diary)" };
  if (s.source === "newspaper") return { label: "Newspaper", color: "var(--k-newspaper)" };
  if (s.source === "pocket") return { label: "Recording", color: "var(--k-transcript)" };
  return { label: "Source", color: "var(--k-other)" };
}

export type OpenCitation = (itemId: string, anchor: unknown) => void;

/** A URL's host, or "" when it does not parse -- never a throw during render. */
function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return "";
  }
}

/** A fetched source's own address (http/https only, and parseable), or null. */
function webLink(s: ChatSource): string | null {
  return s.source === "web" && /^https?:\/\//i.test(s.link || "") && hostOf(s.link) ? s.link : null;
}

export function openSource(s: ChatSource, onOpen?: OpenCitation) {
  const link = webLink(s);
  if (link) {
    window.open(link, "_blank", "noopener,noreferrer");
    return;
  }
  if (s.item_id && onOpen) onOpen(s.item_id, s.anchor);
}

export function Sources({ sources, onOpen }: { sources: ChatSource[]; onOpen?: OpenCitation }) {
  if (sources.length === 0) return null;
  return (
    <ol className="sources" aria-label="sources (untrusted)">
      {sources.map((s, i) => {
        const kind = sourceKind(s);
        const body = (
          <>
            <span className="source-n" aria-hidden="true">
              {i + 1}
            </span>
            <span className="source-head">
              <span className="kind-badge" style={{ ["--kind" as string]: kind.color }}>
                {kind.label}
              </span>
              <span className="sr-only">[untrusted source] </span>
              <span className="source-label" dir="auto">
                {provenance(s)}
              </span>
            </span>
            <blockquote className="source-quote" dir="auto">
              {s.text}
            </blockquote>
          </>
        );
        return (
          <li key={i} className="source" data-untrusted="true">
            {webLink(s) ? (
              <a className="source-open" href={webLink(s) as string} target="_blank" rel="noopener noreferrer">
                {body}
              </a>
            ) : s.item_id ? (
              <button type="button" className="source-open" onClick={() => openSource(s, onOpen)}>
                {body}
              </button>
            ) : (
              <div className="source-open">{body}</div>
            )}
          </li>
        );
      })}
    </ol>
  );
}
