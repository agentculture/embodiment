// components/LiveControl.tsx
//
// The Live voice button, its note and the waveform strip, moved out of App.tsx unchanged (the 400-line cap).

import { startVoice, stopVoice } from "../api/control";
import type { EventStreamSnapshot } from "../hooks/useEventStream";
import type { RunControl } from "../appShared";
import { Waveform, type WaveformProps } from "./Waveform";

export type WaveformOptions = Pick<
  WaveformProps,
  | "contextFactory"
  | "raf"
  | "nowFn"
  | "listenerAnalyser"
  | "measureSize"
  | "resizeObserverFactory"
  | "devicePixelRatioFn"
  | "styleReader"
>;

export function LiveControl({
  voiceOn,
  micHot,
  runControl,
  appliedSecret,
  stream,
  waveformOptions,
}: {
  voiceOn: boolean;
  micHot: boolean | null;
  runControl: RunControl;
  appliedSecret: string;
  stream: EventStreamSnapshot;
  waveformOptions: WaveformOptions | undefined;
}) {
  return (
  <div className="live-wrap" data-on={voiceOn ? "true" : undefined}>
    <button
      type="button"
      className="live"
      aria-pressed={voiceOn}
      data-hot={micHot ? "true" : undefined}
      aria-label={voiceOn ? "End live voice" : "Live voice"}
      aria-describedby="live-note"
      title={voiceOn ? "End live voice with Gwen" : "Talk with Gwen live through the room microphone"}
      onClick={() =>
        void (voiceOn
          ? runControl("stop", () => stopVoice(appliedSecret))
          : runControl("start", () => startVoice(appliedSecret)))
      }
    >
      <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
        <path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4" />
      </svg>
    </button>
    <span id="live-note" className="sr-only">
      {voiceOn ? (micHot ? "Listening through the room microphone." : "Muted.") : "Off."}{" "}
      {stream.s2sRole
        ? `The gateway advertises a speech-to-speech role (${stream.s2sRole}); this page does not use it yet.`
        : "No speech-to-speech role is advertised by the gateway."}
    </span>
    <section className="strip" aria-label="Waveform" data-on={voiceOn ? "true" : undefined}>
      <h2 className="sr-only">Waveform</h2>
      <Waveform features={stream.features} {...waveformOptions} />
    </section>
  </div>
  );
}
