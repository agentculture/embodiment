// components/RunsPane.tsx
//
// The runs pane of the Ask view (D5 t22; design: the Runs aside of docs/d5/design/Main.dc.html):
// each run that is not finished as a card with its dot, its question with the choices and an
// answer field, steer and stop, the same controls as the Runs view; a finished run is one row
// that opens in the Runs view. Run text is untrusted: text with dir="auto".
import { arrivalTime, shortRunId } from "../api/arrivals";
import { isFinished, runState, runWord, sortRuns, type Run, type RunsClientOptions } from "../api/runs";
import type { RunsView as RunsData } from "../hooks/useRuns";
import { RunQuestions, SteerForm, StopControl } from "./RunControls";
import { StateDot } from "./StateDot";
import "../styles/runs.css";

export interface RunsPaneProps {
  data: RunsData;
  secret?: string;
  clientOptions?: RunsClientOptions;
  /** Open a run in the Runs view. */
  onOpen: (runId: string) => void;
  now?: number;
}

/** How many finished runs the pane lists (the Runs view lists them all). */
export const FINISHED_SHOWN = 3;

function Card({ run, data, secret, clientOptions, now, onOpen }: { run: Run; now: number; onOpen: (id: string) => void } & Omit<RunsPaneProps, "onOpen" | "now">) {
  const props = {
    run,
    secret,
    clientOptions,
    onChanged: data.refresh,
    onNote: (kind: "Answered" | "Steered" | "Stopping", text: string) => data.addNote(run.runId, kind, text),
  };
  return (
    <section className="run-card" aria-label={`Run ${runWord(run).toLowerCase()}`} data-state={runState(run)} data-untrusted="true">
      <div className="run-card__head">
        <StateDot state={runState(run)} />
        <b>{runWord(run)}</b>
        <span className="run-item__id">{shortRunId(run.runId)}</span>
        <span className="run-item__time">{arrivalTime(run.updatedAt, now)}</span>
      </div>
      {run.task && <div className="run-card__task" dir="auto">{run.task}</div>}
      <RunQuestions {...props} />
      <SteerForm {...props} />
      <div className="run-row">
        <StopControl {...props} />
        <button type="button" className="run-btn" onClick={() => onOpen(run.runId)}>
          Open
        </button>
      </div>
    </section>
  );
}

export function RunsPane({ data, secret = "", clientOptions, onOpen, now }: RunsPaneProps) {
  const clock = now ?? Date.now() / 1000;
  const list = sortRuns(data.runs);
  const active = list.filter((r) => !isFinished(r));
  const ended = list.filter(isFinished).slice(0, FINISHED_SHOWN);
  if (data.status === "off") return <p className="side-empty">Runs are not set up here.</p>;
  if (list.length === 0) return <p className="side-empty">{data.status === "loading" ? "Loading runs" : "No runs yet."}</p>;
  return (
    <div className="runs-pane">
      {data.status === "unavailable" && <p className="runs__note">Core not reachable: states may be old.</p>}
      {active.map((r) => (
        <Card key={r.runId} run={r} data={data} secret={secret} clientOptions={clientOptions} now={clock} onOpen={onOpen} />
      ))}
      {ended.map((r) => (
        <button key={r.runId} type="button" className="run-item" onClick={() => onOpen(r.runId)} aria-label={`Open run ${shortRunId(r.runId)}`} data-untrusted="true">
          <StateDot state={runState(r)} />
          <b dir="auto">{r.task ?? `Run ${shortRunId(r.runId)}`}</b>
          <span className="run-item__time">{arrivalTime(r.updatedAt, clock)}</span>
          <span className="run-item__sub">{runWord(r)}</span>
          <span className="run-item__id">{shortRunId(r.runId)}</span>
        </button>
      ))}
    </div>
  );
}
