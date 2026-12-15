// components/RunsView.tsx
//
// The Runs view (D5 t22; design: docs/d5/design/Runs.dc.html): the list of runs, each with its
// dot and one word, and the run that is open with its question, the choices, an answer field,
// steer, stop and its History. The controls are RunControls.tsx; the colour is only ever in a
// dot (app.css, runs.css). A run's task, harness and words are untrusted: text with dir="auto".
import { useEffect, useState } from "react";
import { arrivalTime, shortRunId, STATE_WORDS, type Arrival, type StateId } from "../api/arrivals";
import { mergeHistory } from "../api/runHistory";
import { isFinished, runState, runWord, sortRuns, type Run, type RunsClientOptions } from "../api/runs";
import type { RunsView as RunsData } from "../hooks/useRuns";
import { useRunHistory } from "../hooks/useRunHistory";
import { RunQuestions, SteerForm, StopControl } from "./RunControls";
import { StateDot } from "./StateDot";
import "../styles/runs.css";

export interface RunsViewProps {
  data: RunsData;
  arrivals: readonly Arrival[];
  secret?: string;
  clientOptions?: RunsClientOptions;
  /** The run open in the detail, by id; the first of the list when none (or one that is gone). */
  selectedId: string | null;
  onSelect: (runId: string) => void;
  /** Epoch seconds, for "3 min"; defaults to the real clock. */
  now?: number;
}

const LEGEND: StateId[] = ["waiting", "running", "done", "failed", "stopped"];

export const runTitle = (run: Run): string => run.task ?? `Run ${shortRunId(run.runId)}`;

const clockOf = (at: number): string =>
  new Date(at * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

function RunItem({ run, current, now, onSelect }: { run: Run; current: boolean; now: number; onSelect: () => void }) {
  return (
    <button type="button" className="run-item" aria-current={current ? "true" : undefined} onClick={onSelect} data-untrusted="true">
      <StateDot state={runState(run)} />
      <b dir="auto">{runTitle(run)}</b>
      <span className="run-item__time">{arrivalTime(run.updatedAt, now)}</span>
      <span className="run-item__sub">
        {runWord(run)}
        {run.harness && (
          <>
            {" · "}
            <span dir="auto">{run.harness}</span>
          </>
        )}
      </span>
      <span className="run-item__id">{shortRunId(run.runId)}</span>
    </button>
  );
}

const PARTIAL_LINE = "Partial: the run's events could not be read.";

function History({
  run,
  arrivals,
  notes,
  secret,
  clientOptions,
}: { run: Run; arrivals: readonly Arrival[]; notes: RunsData["notes"] } & Pick<RunsViewProps, "secret" | "clientOptions">) {
  const mine = notes[run.runId];
  const named = arrivals.filter((a) => a.runId === run.runId).length;
  const { served, partial } = useRunHistory({
    runId: run.runId,
    secret,
    clientOptions,
    version: `${run.updatedAt}|${run.coreState ?? run.state}|${named}|${mine?.length ?? 0}`,
  });
  const rows = mergeHistory(run, served, arrivals, mine);
  return (
    <section className="run-history" aria-label="History">
      <h3>History</h3>
      {partial && <p className="run-history__partial">{PARTIAL_LINE}</p>}
      <ol>
        {rows.map((r) => (
          <li key={r.key}>
            {r.state ? <StateDot state={r.state} /> : <span className="run-mark" aria-hidden="true" />}
            <span className="run-history__time">{clockOf(r.at)}</span>
            <b>{r.word}</b>
            {r.text && <span dir="auto">{r.quoted ? `“${r.text}”` : r.text}</span>}
          </li>
        ))}
      </ol>
    </section>
  );
}

function Detail({ run, arrivals, data, secret, clientOptions }: { run: Run } & Pick<RunsViewProps, "arrivals" | "data" | "secret" | "clientOptions">) {
  const finished = isFinished(run);
  const props = {
    run,
    secret,
    clientOptions,
    onChanged: data.refresh,
    onNote: (kind: "Answered" | "Steered" | "Stopping", text: string) => data.addNote(run.runId, kind, text),
  };
  return (
    <section className="run-detail" aria-label="Run" data-untrusted="true">
      <div className="run-detail__head">
        <StateDot state={runState(run)} />
        <h2 dir="auto">{runTitle(run)}</h2>
        <span className="run-detail__id">{shortRunId(run.runId)}</span>
        {run.harness && <span className="run-detail__meta" dir="auto">{run.harness}</span>}
        {!finished && <StopControl {...props} />}
      </div>
      {!finished && <RunQuestions {...props} />}
      {!finished && <SteerForm {...props} />}
      <History run={run} arrivals={arrivals} notes={data.notes} secret={secret} clientOptions={clientOptions} />
    </section>
  );
}

/** How often the list's time labels are read again: they count whole minutes. */
const CLOCK_TICK_MS = 15_000;

const STATUS_LINES: Partial<Record<RunsData["status"], string>> = {
  loading: "Loading runs",
  off: "Runs are not set up here.",
  error: "Runs could not be loaded.",
};

export function RunsView({ data, arrivals, secret = "", clientOptions, selectedId, onSelect, now }: RunsViewProps) {
  // The clock moves (review of PR 133, S10): it had been fixed when the view mounted, so a run
  // updated later read "now" until a remount. A tick re-renders the labels; a render reads the
  // time again. A given `now` (tests) is used as it is.
  const [, setTick] = useState(0);
  useEffect(() => {
    if (now !== undefined) return;
    const id = window.setInterval(() => setTick((t) => t + 1), CLOCK_TICK_MS);
    return () => window.clearInterval(id);
  }, [now]);
  const clock = now ?? Date.now() / 1000;
  const list = sortRuns(data.runs);
  // The run shown stays the run shown: the poll re-sorts the list, and a Stop confirmation or a
  // typed steer belongs to the run it was opened on. The first of the list is only the start.
  const [shown, setShown] = useState<string | null>(null);
  const byId = (id: string | null) => (id === null ? undefined : list.find((r) => r.runId === id));
  const open = byId(selectedId) ?? byId(shown) ?? list[0] ?? null;
  const openId = open?.runId ?? null;
  useEffect(() => {
    setShown(openId);
  }, [openId]);
  const line = STATUS_LINES[data.status];
  return (
    <div className="runs">
      <section className="runs__list" aria-label="Runs">
        <h1 className="view__title">Runs</h1>
        {data.status === "unavailable" && <p className="runs__note">Core not reachable: states may be old.</p>}
        {line && <p className="runs__note">{line}</p>}
        {!line && list.length === 0 && <p className="runs__note">No runs yet.</p>}
        {list.map((r) => (
          <RunItem key={r.runId} run={r} current={open?.runId === r.runId} now={clock} onSelect={() => onSelect(r.runId)} />
        ))}
        <ul className="runs__legend" aria-label="States">
          {LEGEND.map((s) => (
            <li key={s} aria-label={STATE_WORDS[s]}>
              <StateDot state={s} showWord />
            </li>
          ))}
        </ul>
      </section>
      {open && <Detail key={open.runId} run={open} arrivals={arrivals} data={data} secret={secret} clientOptions={clientOptions} />}
    </div>
  );
}
