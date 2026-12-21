// ReadAloud.tsx
//
// Read an item aloud on this device (embodiment#107, plan t4): the page asks
// the daemon for the next unit (api/reading.ts), synthesises its text with
// POST /api/speak, plays the WAV here, and reports the unit heard ONLY from the
// audio's `ended` event for that unit's exact position. A pause, an audio
// error, Stop reading, moving to another paragraph, or the page going away
// (reload, unmount) bumps a session token, so a late `ended` can never report a
// unit that was not heard to its end. While one unit plays, the following one's
// audio is synthesised (prefetch), so speech does not stall between paragraphs.
// The prefetch never asks the daemon for that unit: next?section=&paragraph= is
// a seek that re-pins the cursor (deviation d1), and seeking ahead while this
// unit plays would make a reload skip it. The following text comes from the
// reader's own copy of the item (`peekFollowing`); once this unit is heard, the
// page asks next at the cursor (a small JSON call) and plays the prefetched
// audio when its text is the unit's text, else synthesises it then.
// Previous / Next paragraph are seeks: their unit is reported heard on ended
// like any other. The daemon owns the cursor (h16).
//
// The dock's look is the approved mockup (scratchpad mockup107, 2026-10-26):
// one segment per paragraph of the section, the playing one filling with its
// audio's currentTime/duration; the same value drives the paragraph's edge line
// in the reader and the section's share of the map (see `progressOf`).

export type {
  AudioFactory,
  ListenControls,
  ListenState,
  ListenStatus,
  UseReadAloudOptions,
} from "./readAloudShared";
export { deviceKind, neighbour, playedOf, progressOf } from "./readAloudShared";
export { HEAD_MIN_CHARS } from "./readAloudAudio";
export { useReadAloud } from "./useReadAloud";
export { RING_DELAY_MS, ReadAloudDock } from "./ReadAloudDock";
export type { ReadAloudDockProps, SectionChoice } from "./ReadAloudDock";
