// chatThread.tsx
//
// One turn of the thread (a question or an answer), moved out of Chat.tsx
// unchanged (the 400-line cap): the same elements, classes and texts.

import type { ChatClientOptions, ChatSource } from "../api/chat";
import { stripCitations } from "../api/citations";
import type { LiveMap } from "../api/liveText";
import { textDir } from "./markdown";
import { SpeakButton } from "./AudioControls";
import { CorrectionLine } from "./CorrectionLine";
import { Answer } from "./chatAnswer";
import { LivePanel, Reasoning, type Message } from "./chatMessages";
import { ReadCard, Sources, readableSource } from "./chatSources";

export function ThreadTurn({
  m,
  liveText,
  secret,
  clientOptions,
  onOpenCitation,
  onReadAloud,
}: {
  m: Message;
  liveText: LiveMap;
  secret: string;
  clientOptions?: ChatClientOptions;
  onOpenCitation?: (itemId: string, anchor: unknown) => void;
  onReadAloud?: (itemId: string) => void;
}) {
  return (
    m.role === "user" ? (
      <li key={m.key} className="turn turn--q" data-role="user">
        <span className="sr-only">user: </span>
        <p className="question" dir={textDir(m.text)}>
          {m.text}
        </p>
      </li>
    ) : (
      <li
        key={m.key}
        className="turn turn--a"
        data-role="assistant"
        data-follow-up={m.followUp ? "true" : undefined}
      >
        <span className="sr-only">assistant: </span>
        {m.waiting ? (
          <>
            <p className="answer answer--pending answer--waiting" role="status">
              Still working on this. The answer will appear here, even if you leave and come back.
            </p>
            <LivePanel view={liveText[m.waiting]} />
          </>
        ) : m.note ? (
          <p className="answer-fallback" role="note">
            {m.note}
          </p>
        ) : m.silent ? (
          <>
            <Reasoning text={m.reasoning} />
            <p className="answer-silent">
              <span className="answer-silent__dot" aria-hidden="true" />
              Silent
            </p>
          </>
        ) : (
        <>
        <Reasoning text={m.reasoning} />
        <div className="answer" dir="auto">
          <Answer text={m.text} sources={m.sources} reveal={!!m.reveal} onOpen={onOpenCitation} />
        </div>
        {m.fallback && (
          <p className="answer-fallback" role="note">
            Fixed reply: the model&apos;s answer was not used (<code>{m.fallback}</code>).
          </p>
        )}
        {m.correction && <CorrectionLine text={m.correction} />}
        <div className="answer-tools">
          <SpeakButton text={stripCitations(m.text, m.sources.length)} secret={secret} clientOptions={clientOptions} />
          {m.sources.length > 0 && (
            <span className="answer-count">
              {m.sources.length === 1 ? "1 source" : `${m.sources.length} sources`}
            </span>
          )}
        </div>
        <Sources sources={m.sources} onOpen={onOpenCitation} />
        {onReadAloud && readableSource(m.sources) && (
          <ReadCard source={readableSource(m.sources) as ChatSource} onRead={onReadAloud} />
        )}
        </>
        )}
      </li>
    )
  );
}
