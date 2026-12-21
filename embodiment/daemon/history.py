"""Past conversations for the page's history pane, read from the session logs.

Every conversation already lands in a private, size-bounded per-session log
(``<state dir>/sessions/<safe name>.jsonl``, one ``{"role", "text", "ts"}`` line
per turn; :meth:`embodiment.daemon.state.DaemonState.open_transcript`). This
module only READS those files, so the history the page shows is the same on
every device and nothing new is written anywhere. Operator, 2026-10-24: "What
about chat history? It should be on the left pane."

Bounded and never raising: at most :data:`MAX_CONVERSATIONS` files, the newest
first; at most :data:`MAX_TURNS` turns of one conversation; a line that does not
parse is skipped; an unreadable file is left out. Conversation ids are the log
file stems, which the state module already restricts to a safe charset; an id
outside :data:`_ID_CHARS` is refused, so a request can never name a path.
"""

from __future__ import annotations

# isort: off
from embodiment.daemon.history_constants import ARRIVAL_IDS_FIELD, CORRECTION_FIELD  # noqa: F401
from embodiment.daemon.history_constants import CORRECTION_RUN_CLAIM, CORRECTS_FIELD  # noqa: F401
from embodiment.daemon.history_constants import EVIDENCE, MAX_CONVERSATIONS  # noqa: F401
from embodiment.daemon.history_constants import MAX_TURNS, ROLES, SETTLED_NAME  # noqa: F401
from embodiment.daemon.history_constants import SETTLE_AFTER_S, STAMP_CREATED  # noqa: F401
from embodiment.daemon.history_constants import STAMP_GENERATED, STAMP_RECEIVED  # noqa: F401
from embodiment.daemon.history_constants import STAMP_RECORDED, STAMP_TRANSCRIBED  # noqa: F401
from embodiment.daemon.history_constants import STAMP_TYPES, STAMP_WITNESSED  # noqa: F401
from embodiment.daemon.history_constants import STARTED_BY_ARRIVAL, STARTED_BY_FIELD  # noqa: F401
from embodiment.daemon.history_constants import TITLE_CHARS, TURN_REF_FIELD, VIA_CLIP  # noqa: F401
from embodiment.daemon.history_constants import VIA_EVENT, VIA_GENERATED, VIA_MESH  # noqa: F401
from embodiment.daemon.history_constants import VIA_RECORDED, VIA_SPOKEN, VIA_TYPED  # noqa: F401
from embodiment.daemon.history_constants import VIA_UNKNOWN, VIA_UPLOADED  # noqa: F401
from embodiment.daemon.history_constants import _CLIP_ORIGINS, _ID_CHARS  # noqa: F401
from embodiment.daemon.history_constants import _MAX_ARRIVAL_IDS, _MAX_ID_CHARS  # noqa: F401
from embodiment.daemon.history_constants import _MAX_REF_CHARS, _REF_CHARS  # noqa: F401
from embodiment.daemon.history_constants import _SHA256_CHARS, _STAMP_BY, _USER_VIAS  # noqa: F401
from embodiment.daemon.history_funcs import _arrival_ids, _correction, _corrects  # noqa: F401
from embodiment.daemon.history_funcs import _mesh_agent, _recording, _stamps  # noqa: F401
from embodiment.daemon.history_funcs import _started_by, _summary, _turn_ref, _turns  # noqa: F401
from embodiment.daemon.history_funcs import _valid_id, _via, clip_via, rfc3339, stamp  # noqa: F401
from embodiment.daemon.history_funcs import stamps, valid_ref  # noqa: F401
from embodiment.daemon.history_store import ConversationHistory, SettledLedger  # noqa: F401
from embodiment.daemon.history_store import settled  # noqa: F401

# isort: on
