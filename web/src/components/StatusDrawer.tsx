// components/StatusDrawer.tsx
//
// The status drawer: room voice, push, recall and degradations, moved out of App.tsx unchanged (the 400-line cap).

import type { EventStreamSnapshot } from "../hooks/useEventStream";
import { setMicMute, startVoice, stopVoice } from "../api/control";
import { ACTION_LABEL, Icon, type ControlAction, type RunControl, type Setter } from "../appShared";
import { VoiceControls } from "./VoiceControls";
import { PushSwitch } from "./PushSwitch";
import { RemoteViewers } from "./RemoteViewers";
import { RecallModeIndicator } from "./RecallModeIndicator";
import { DegradationsLog } from "./DegradationsLog";

export function StatusDrawer({
  drawerOpen,
  setDrawerOpen,
  voiceOn,
  micHot,
  runControl,
  appliedSecret,
  controlRefusal,
  stream,
}: {
  drawerOpen: boolean;
  setDrawerOpen: Setter<boolean>;
  voiceOn: boolean;
  micHot: boolean | null;
  runControl: RunControl;
  appliedSecret: string;
  controlRefusal: { action: ControlAction; code: string } | null;
  stream: EventStreamSnapshot;
}) {
  return (
    <>
  <div className="sheet-scrim" hidden={!drawerOpen} onClick={() => setDrawerOpen(false)} />
  <section id="status-drawer" className="drawer" aria-label="Status" hidden={!drawerOpen}>
    <div className="drawer__head">
      <h2>Status</h2>
      <button type="button" className="icon-btn" aria-label="Close status" onClick={() => setDrawerOpen(false)}>
        <Icon d="M6 6l12 12M18 6 6 18" />
      </button>
    </div>
    <section className="drawer__section">
      <h3 className="drawer__title">Room voice</h3>
      <p className="drawer__note">Gwen listens through the room microphone on the rig, not this device.</p>
      <VoiceControls
        voiceOn={voiceOn}
        micHot={micHot}
        onStart={() => void runControl("start", () => startVoice(appliedSecret))}
        onStop={() => void runControl("stop", () => stopVoice(appliedSecret))}
        // `hot` means capturing and NOT muted, so the new `muted` value is the current `hot`.
        onToggleMute={() => void runControl("mute", () => setMicMute(appliedSecret, Boolean(micHot)))}
      />
      {controlRefusal && (
        <p className="control-refusal" role="alert">
          refused ({ACTION_LABEL[controlRefusal.action]}): {controlRefusal.code}
        </p>
      )}
    </section>
    <section className="drawer__section">
      <PushSwitch secret={appliedSecret} />
    </section>
    <section className="drawer__section">
      <h3 className="drawer__title">Recall</h3>
      <div className="indicator-row">
        <RemoteViewers clients={stream.clients} />
        <RecallModeIndicator
          degradations={stream.degradations}
          seededMode={stream.recallStatusMode}
          configuredMode={stream.recallConfiguredMode}
        />
      </div>
    </section>
    <section className="drawer__section">
      <h3 className="drawer__title">Degradations</h3>
      <DegradationsLog entries={stream.degradations} />
    </section>
  </section>
    </>
  );
}
