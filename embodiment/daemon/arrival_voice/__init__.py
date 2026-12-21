"""An arrival in the audio: a tone when it comes, then Gwen's words at a gap (D5 t19).

Spec claim c44, honesty condition h32 and obligation o10 (culture-agents
``docs/specs/2026-12-12-d5-embodiment-integration.md``). An arrival (the end, question or
failure of a run Gwen started, or an event a workflow relayed) is heard without talking
over the operator:

- **The tone.** When an arrival of a level that speaks comes, a short tone is played as
  raw samples through the playback path (the path the daemon's warm-up silence takes), if
  live voice is on, nobody holds the floor and Gwen is not speaking. Otherwise it is
  skipped and counted, never deferred: a tone is "something arrived", and a late one says
  nothing true. Arrivals that come together share one tone.
- **The words.** Gwen's own words about it, the reply of the turn the daemon started for
  it (:mod:`embodiment.daemon.arrival_turns`), wait for a gap, nobody holding the floor and
  Gwen not speaking (so after her reply), inside the arrival's window
  (:data:`ARRIVAL_SPEECH_WINDOW_S` from when Gwen received it). They are spoken through
  the Unprompted seam (:class:`embodiment.daemon.recall_events.Unprompted`: dedup,
  window, floor, busy, speakable), one sentence at a time, and dropped after the window;
  the arrival stays in the chat and in her next turn either way.
- **Barge-in** stops the words like any speech: the daemon's own barge-in path stops the
  voice, and the seam checks the floor before every sentence, so nothing more is said.
  Neither the ears thread nor the barge-in path is changed for this.

**The level cap** (:data:`ENV_SPEECH_LEVEL`) is Gwen's configuration: ``off`` (the
default: nothing is heard, no tone and no words), ``normal`` lets normal and urgent
arrivals be heard, ``urgent`` only urgent ones. Quiet is "chat only" and is never heard.
A value that is none of these is read as ``off`` (the narrowest choice: a mistyped setting
never makes her speak) and status says the setting was not valid.

Pure orchestration over an injected :class:`AudioHost`; the counters are in memory.
"""

from __future__ import annotations

from embodiment.voice import BARGE_IN_BOUND_S  # noqa: F401

# isort: off
from embodiment.daemon.arrival_voice.types import ALREADY_SEEN, ARRIVAL_AUDIO_FAULT  # noqa: F401
from embodiment.daemon.arrival_voice.types import ARRIVAL_SPEECH_WINDOW_S  # noqa: F401
from embodiment.daemon.arrival_voice.types import ARRIVAL_TONE_FAILED, AudioHost  # noqa: F401
from embodiment.daemon.arrival_voice.types import CAPPED, CLOSED  # noqa: F401
from embodiment.daemon.arrival_voice.types import DEFAULT_SPEECH_LEVEL  # noqa: F401
from embodiment.daemon.arrival_voice.types import ENV_SPEECH_LEVEL, FAILED  # noqa: F401
from embodiment.daemon.arrival_voice.types import INTERRUPTED, MAX_WAITING_WORDS  # noqa: F401
from embodiment.daemon.arrival_voice.types import MERGED, OFF, OUTSIDE_WINDOW, PLAYED  # noqa: F401
from embodiment.daemon.arrival_voice.types import POLL_S, QUEUED, QuietReplies  # noqa: F401
from embodiment.daemon.arrival_voice.types import SKIPPED_BUSY, SKIPPED_FLOOR_HELD  # noqa: F401
from embodiment.daemon.arrival_voice.types import SKIPPED_LEVEL, SKIPPED_VOICE_OFF  # noqa: F401
from embodiment.daemon.arrival_voice.types import SOURCE, SPOKEN, SpeechCap  # noqa: F401
from embodiment.daemon.arrival_voice.types import TONE_AMPLITUDE, TONE_FADE_S  # noqa: F401
from embodiment.daemon.arrival_voice.types import TONE_HZ, TONE_S, WAITING, _CAPS  # noqa: F401
from embodiment.daemon.arrival_voice.types import _LEVEL, _Quiet, _RETRY, _Words  # noqa: F401
from embodiment.daemon.arrival_voice.types import _received, speech_level_cap  # noqa: F401
from embodiment.daemon.arrival_voice.types import tone_pcm  # noqa: F401
from embodiment.daemon.arrival_voice.service import ArrivalVoice  # noqa: F401

# isort: on
