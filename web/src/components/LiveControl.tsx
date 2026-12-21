// components/LiveControl.tsx
//
// The Live voice button, its note and the waveform strip, moved out of App.tsx unchanged (the 400-line cap).

import { startVoice, stopVoice } from "../api/control";
import type { DeviceEar } from "../hooks/useDeviceEar";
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

const ENDED = new Set(["denied", "dropped", "away", "failed"]);

/** Device voice (d8): which ear is active, as one word and a tone for its dot. */
export function earTag(device: DeviceEar | undefined, ear: string | null): { word: string; tone: string } {
  if (device && ENDED.has(device.state)) return { word: device.state, tone: "warn" };
  if (device?.state === "starting") return { word: "starting", tone: "wait" };
  if (!ear) return { word: "off", tone: "off" };
  return { word: ear === "host" ? "room" : ear, tone: "on" };
}

export function LiveControl({
  voiceOn,
  micHot,
  runControl,
  appliedSecret,
  stream,
  waveformOptions,
  device,
}: {
  voiceOn: boolean;
  micHot: boolean | null;
  runControl: RunControl;
  appliedSecret: string;
  stream: EventStreamSnapshot;
  waveformOptions: WaveformOptions | undefined;
  /** Device voice (d8); in "device" mode Live is this page's own microphone and speaker. */
  device?: DeviceEar;
}) {
  const onDevice = device?.mode === "device";
  const pressed = onDevice ? device.state === "starting" || device.state === "live" : voiceOn;
  const hot = onDevice ? device.state === "live" : micHot;
  const where = onDevice ? "this device" : "the room microphone";
  const ear = stream.mic?.data.ear;
  const tag = stream.deviceEarPath ? earTag(device, typeof ear === "string" ? ear : null) : null;
  return (
  <div className="live-wrap" data-on={pressed ? "true" : undefined}>
    <button
      type="button"
      className="live"
      aria-pressed={pressed}
      data-hot={hot ? "true" : undefined}
      aria-label={pressed ? "End live voice" : "Live voice"}
      aria-describedby="live-note"
      title={pressed ? "End live voice with Gwen" : `Talk with Gwen live through ${where}`}
      onClick={() => {
        if (onDevice) {
          device.toggle();
          return;
        }
        void (voiceOn
          ? runControl("stop", () => stopVoice(appliedSecret))
          : runControl("start", () => startVoice(appliedSecret)));
      }}
    >
      <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
        <path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4" />
      </svg>
    </button>
    <span id="live-note" className="sr-only">
      {pressed ? (hot ? `Listening through ${where}.` : "Muted.") : "Off."}{" "}
      {stream.s2sRole
        ? `The gateway advertises a speech-to-speech role (${stream.s2sRole}); this page does not use it yet.`
        : "No speech-to-speech role is advertised by the gateway."}
    </span>
    {tag && (
      <span className="ear-tag" data-tone={tag.tone} title="Which ear Gwen listens with">
        <span className="ear-tag__dot" aria-hidden="true" />
        {tag.word}
      </span>
    )}
    <section className="strip" aria-label="Waveform" data-on={voiceOn ? "true" : undefined}>
      <h2 className="sr-only">Waveform</h2>
      <Waveform features={stream.features} {...waveformOptions} />
    </section>
  </div>
  );
}
