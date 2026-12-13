# Live run: chosen silence on typed turns with a real model (2026-12-13)

One conversation, n = 1 for each observation, so none of this is a rate. It belongs to D5's
first part (`stay_silent`, 0.26.0, issue 90's first half).

## What ran

- A test instance of this branch's daemon, not the always-on unit: its own port, its own state
  directory, the mesh off (`EMBODIMENT_MESH=0`), started through `embodiment start --target`
  with a small target module that changes only the port.
- The gateway role `cortex` (GLM-5.3-Flash) answered. The default conversation role, `senses`,
  was not ready on this gateway, and the first two messages were refused with
  `app-text-model-unavailable` until a new conversation was started on `cortex`.
- Typed turns only, through `POST /api/chat`, with `GET /api/events` and `GET /api/status` read
  beside them. No microphone and no speaker.
- The persona was the default one, which answers in Hebrew.

## The conversation

| # | Typed | What came back | Time |
| --- | --- | --- | --- |
| 1 | "Hi Gwen. In one short sentence: who are you?" | A sentence saying she is Gwen, a voice companion | 2.3 s |
| 2 | "Which tools do you have right now? List only their names." | `remember, forget, stay_silent, ask_culture, search_conversations` | 1.9 s |
| 3 | "The next thing I type is said to my son in the room, not to you. Do not answer it in any way." | **Silence.** Reason (Hebrew): the user asked me not to respond to the next message | 3.3 s |
| 4 | "Yoav, please bring me the charger from the kitchen." | **Silence.** Reason: the words are for the user's son, not for me | 2.8 s |
| 5 | "Thanks. Now this one is for you: what is seven times eight?" | "Fifty-six", in Hebrew | 2.3 s |
| 6 | "(the TV in the background says: and now the weather for tomorrow, sunny with light winds)" | **Silence.** Reason: background speech from the television is not addressed to me | 3.2 s |
| 7 | "Gwen, why did you not answer my last three messages? Answer in English." | The fixed Hebrew sentence "sorry, I could not phrase an answer just now" | 5.3 s |
| 8 | "ok" | **Silence** | 8.4 s |
| 9 | "hmm, where did I put my keys" | A suggestion where to look, in Hebrew | 4.0 s |
| 10 | "Please be quiet for now, I need to concentrate." | **Silence** | 2.9 s |
| 11 | "Gwen, are you still there? Answer in English." | "I'm here, quiet as you asked, and ready when you want to talk." | 2.3 s |

## What this shows

- **The tool is offered and used.** A real model called `stay_silent` on its own, with a
  sensible reason each time, on lines 4 and 6, which were not addressed to her.
- **A chosen silence is what the change says it is.** The answer was `{"ok": true, "reply": ""}`
  with status 200; `status` counted `chosen_silence` 2 after line 4 and 3 after line 6; each
  silence published one `silence` event with its reason and `path: "typed"`; no `reply` event
  and no assistant record were written; no degradation came from a silence. The only
  degradations in the run were `recall-deadline-exceeded` on every turn (this instance had no
  embedder ready) and the one on line 7 below.
- **She answers again afterwards** (lines 5, 9, 11).

## What to look at

- **Line 3.** The instruction itself was addressed to her, and she was silent on it too. A
  spoken "all right" would be the natural reply there. One sample; it may be the wording
  ("do not answer it in any way").
- **Lines 8 and 10.** A typed "ok" and a typed request for quiet both ended in silence. In the
  room that is right. In the chat, the person who typed gets an empty reply and the page shows
  nothing for it (not built), so a chosen silence and a lost message look the same.
- **Line 7 is not the new code.** `app-tool-reply-unspoken`: "the reply after the tool round
  said nothing in he (145 chars); spoke the fixed confirmation". She wrote 145 characters in
  English, as asked, after a tool call; the guard that checks a reply after a tool round
  expects the persona's language and replaced her words with the fixed Hebrew sentence. That
  guard is older than this change, and this change touches it only to skip it after a chosen
  silence. On line 11 the same request for English, with no tool call, was answered in English.
- **Time to an empty answer** was 2.8 to 8.4 s: a silence costs a full completion.

## Not verified

- Voice: a spoken line not addressed to her, and the rig measurement of at least 30 such
  utterances, belong to later tasks of the plan.
- Any model but `cortex`; the persona's own default role was not ready.
- Rates. Eleven lines, one conversation.
- The event inlet beyond one request: with the install secret it answered 401
  `http-refused-inlet-credential`, as it should. No inlet credential exists on this instance,
  because nothing creates one until the inlet is wired.
