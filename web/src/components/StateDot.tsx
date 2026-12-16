// components/StateDot.tsx
//
// One state, one word with a dot (the legend of docs/d5/design/Arrivals.dc.html). The dot is
// the only place a state has a colour; the word is the dot's accessible name (an SVG title,
// as the design draws it) and, with `showWord`, is also written beside it. The colours and
// shapes are in app.css, keyed on `data-state`.
import { STATE_WORDS, type StateId } from "../api/arrivals";

export interface StateDotProps {
  state: StateId;
  /** Write the word beside the dot (the legend); otherwise it is the dot's title only. */
  showWord?: boolean;
}

/** The two states drawn as a ring (ended well, and stopped or no signal); the rest are solid. */
const RINGS: readonly StateId[] = ["done", "quiet", "stopped"];

export function StateDot({ state, showWord = false }: StateDotProps) {
  const word = STATE_WORDS[state];
  return (
    <span className="state" data-state={state}>
      <svg
        className="state__dot"
        width="10"
        height="10"
        viewBox="0 0 10 10"
        {...(showWord ? { "aria-hidden": true } : { role: "img", "aria-label": word })}
      >
        <title>{word}</title>
        {RINGS.includes(state) ? <circle cx="5" cy="5" r="3.75" strokeWidth="2.5" /> : <circle cx="5" cy="5" r="5" />}
      </svg>
      {showWord && <span className="state__word">{word}</span>}
    </span>
  );
}
