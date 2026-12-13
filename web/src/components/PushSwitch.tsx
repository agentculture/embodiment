// components/PushSwitch.tsx
//
// The Push switch and the legend of what a push is (docs/d5/design/PhonePush.dc.html): a real
// switch, 44 px, with the note "iPhone: from the home screen"; below it the three levels, each
// one word with a dot. A push shows a level and a count and nothing else.
import { usePush, type PushState, type UsePushOptions } from "../hooks/usePush";

const WORDS: Record<PushState, string> = {
  checking: "Checking",
  off: "Off",
  on: "On",
  working: "Working",
  "home-screen": "On iPhone, open Gwen from the home screen to turn push on.",
  unsupported: "This browser cannot receive push.",
  denied: "Notifications are blocked for this site. Allow them in the browser's settings.",
  "server-off": "Push is not set up on this server.",
  failed: "Push could not be changed.",
};

const NOTE = "iPhone: from the home screen";

const LEVELS = [
  { level: "urgent", label: "Urgent · push" },
  { level: "normal", label: "Normal · push" },
  { level: "quiet", label: "Quiet · none" },
] as const;

/** The words under the switch; a failure names its code, and an off that could not be
 *  confirmed with the daemon says so. */
function statusText(state: PushState, detail: string | null): string {
  if (!detail) return WORDS[state];
  if (state === "failed") return `${WORDS[state]} (${detail})`;
  if (state === "off") return `${WORDS[state]}. Could not confirm with Gwen (${detail}).`;
  return WORDS[state];
}

export type PushSwitchProps = UsePushOptions;

export function PushSwitch(props: PushSwitchProps) {
  const { state, detail, available, toggle } = usePush(props);
  const on = state === "on";
  return (
    <div className="push" aria-label="Push settings" role="group">
      <div className="push__row">
        <b className="push__name" id="push-name">
          Push
        </b>
        <span className="push__note">{NOTE}</span>
        <button
          type="button"
          role="switch"
          className="push__switch"
          aria-checked={on}
          aria-labelledby="push-name"
          aria-describedby="push-status"
          aria-disabled={!available}
          data-state={state}
          onClick={toggle}
        >
          <span className="push__track" aria-hidden="true">
            <span className="push__thumb" />
          </span>
        </button>
      </div>
      <p className="push__status" id="push-status" aria-live="polite" data-state={state}>
        {statusText(state, detail)}
      </p>
      <ul className="push__legend" aria-label="Push levels">
        {LEVELS.map(({ level, label }) => (
          <li key={level} className="push__level">
            <span className="push__dot" data-level={level} aria-hidden="true" />
            {label}
          </li>
        ))}
      </ul>
    </div>
  );
}
