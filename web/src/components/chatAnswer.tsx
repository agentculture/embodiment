// chatAnswer.tsx
//
// The answer renderer: revealed words, citations, inline Markdown and lists, moved out of Chat.tsx unchanged (the 400-line cap).

import type { ChatSource } from "../api/chat";
import { splitCitations } from "../api/citations";
import { inlineDir, inlineStrongDir, listDir, parseBlocks, type Inline, type ListBlock } from "./markdown";
import { openSource, type OpenCitation } from "./chatSources";

export function calmMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Words as spans with a staggered delay (pocketchat revealWords); whitespace stays plain text. */
function Words({ text, base }: { text: string; base: number }) {
  const step = Math.min(28, 1400 / Math.max(1, text.split(/\s+/).length));
  let n = base;
  return (
    <>
      {text.split(/(\s+)/).map((part, i) => {
        if (!part) return null;
        if (/^\s+$/.test(part)) return part;
        const delay = Math.round(n * step);
        n += 1;
        return (
          <span key={i} className="chat__word" style={{ animationDelay: `${delay}ms` }}>
            {part}
          </span>
        );
      })}
    </>
  );
}

/** Text with its citation markers as cite buttons; a marker naming no source stays text. */
function CitedText({ text, sources, reveal, onOpen, counter }: {
  text: string;
  sources: ChatSource[];
  reveal: boolean;
  onOpen?: OpenCitation;
  counter: { words: number };
}) {
  return (
    <>
      {splitCitations(text, sources.length).map((part, i) => {
        if (part.kind === "cite") {
          const src = sources[part.n - 1];
          if (!src) return `[${part.n}]`;
          return (
            <button
              key={i}
              type="button"
              className="cite"
              aria-label={`Open source ${part.n}: ${src.title || "source"}`}
              onClick={() => openSource(src, onOpen)}
            >
              {part.n}
            </button>
          );
        }
        if (!reveal) return part.text;
        const node = <Words key={i} text={part.text} base={counter.words} />;
        counter.words += part.text.split(/\s+/).filter(Boolean).length;
        return node;
      })}
    </>
  );
}

interface AnswerCtx {
  sources: ChatSource[];
  reveal: boolean;
  onOpen?: OpenCitation;
  counter: { words: number };
}

function Inlines({ nodes, ctx }: { nodes: Inline[]; ctx: AnswerCtx }) {
  return (
    <>
      {nodes.map((n, i) => {
        switch (n.k) {
          case "br":
            return <br key={i} />;
          case "code":
            return <code key={i}>{n.text}</code>;
          case "strong":
            return <strong key={i}><Inlines nodes={n.c} ctx={ctx} /></strong>;
          case "em":
            return <em key={i}><Inlines nodes={n.c} ctx={ctx} /></em>;
          default:
            return <CitedText key={i} text={n.text} {...ctx} />;
        }
      })}
    </>
  );
}

function MdList({ list, ctx }: { list: ListBlock; ctx: AnswerCtx }) {
  const Tag = list.ordered ? "ol" : "ul";
  const dir = listDir(list);
  return (
    <Tag className="answer__list" dir={dir}>
      {list.items.map((it, i) => (
        <li key={i} dir={inlineStrongDir(it.inline) ?? dir}>
          <Inlines nodes={it.inline} ctx={ctx} />
          {it.children ? <MdList list={it.children} ctx={ctx} /> : null}
        </li>
      ))}
    </Tag>
  );
}

/**
 * An answer rendered from safe Markdown: every node is a React element with text children
 * (never HTML, never a link), citation markers are cite buttons anywhere in it.
 */
export function Answer({
  text,
  sources,
  reveal,
  onOpen,
}: {
  text: string;
  sources: ChatSource[];
  reveal: boolean;
  onOpen?: OpenCitation;
}) {
  const ctx: AnswerCtx = { sources, reveal, onOpen, counter: { words: 0 } };
  return (
    <>
      {parseBlocks(text).map((b, i) => {
        switch (b.type) {
          case "list":
            return <MdList key={i} list={b} ctx={ctx} />;
          case "code":
            return <pre key={i} className="answer__pre" dir="auto"><code>{b.text}</code></pre>;
          case "h":
            return (
              <div key={i} role="heading" aria-level={b.level + 2} className={`answer__h answer__h--${b.level}`} dir={inlineDir(b.inline)}>
                <Inlines nodes={b.inline} ctx={ctx} />
              </div>
            );
          default:
            return <p key={i} className="answer__p" dir={inlineDir(b.inline)}><Inlines nodes={b.inline} ctx={ctx} /></p>;
        }
      })}
    </>
  );
}
