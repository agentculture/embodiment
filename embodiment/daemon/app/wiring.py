"""embodiment.daemon.app.wiring — :class:`DaemonApp`, composed from the ``dx`` mixins.

Re-exported by :mod:`embodiment.daemon.app`; it lives here so the parts that build the app
(:func:`embodiment.daemon.app.entry.main`) import it without importing the package back.
"""

from __future__ import annotations

from embodiment.daemon.app.dx.arrivals import _ArrivalsMixin
from embodiment.daemon.app.dx.barge import _BargeMixin
from embodiment.daemon.app.dx.barge_hold import _BargeHoldMixin
from embodiment.daemon.app.dx.capture import _CaptureMixin
from embodiment.daemon.app.dx.chat import _ChatMixin
from embodiment.daemon.app.dx.dashboard import _DashboardMixin
from embodiment.daemon.app.dx.device_ear import _DeviceEarMixin
from embodiment.daemon.app.dx.drain import _DrainMixin
from embodiment.daemon.app.dx.ears import _EarsMixin
from embodiment.daemon.app.dx.fillers import _FillersMixin
from embodiment.daemon.app.dx.init import _InitMixin
from embodiment.daemon.app.dx.library import _LibraryMixin
from embodiment.daemon.app.dx.lifecycle import _LifecycleMixin
from embodiment.daemon.app.dx.memory_tools import _MemoryToolsMixin
from embodiment.daemon.app.dx.mesh import _MeshMixin
from embodiment.daemon.app.dx.mesh_reply import _MeshReplyMixin
from embodiment.daemon.app.dx.mesh_turn import _MeshTurnMixin
from embodiment.daemon.app.dx.models import _ModelsMixin
from embodiment.daemon.app.dx.personas import _PersonasMixin
from embodiment.daemon.app.dx.recall import _RecallMixin
from embodiment.daemon.app.dx.record import _RecordMixin
from embodiment.daemon.app.dx.roles import _RolesMixin
from embodiment.daemon.app.dx.routes import _RoutesMixin
from embodiment.daemon.app.dx.runs import _RunsMixin
from embodiment.daemon.app.dx.seams import _SeamsMixin
from embodiment.daemon.app.dx.settle import _SettleMixin
from embodiment.daemon.app.dx.setup import _SetupMixin
from embodiment.daemon.app.dx.spoken import _SpokenMixin
from embodiment.daemon.app.dx.status import _StatusMixin
from embodiment.daemon.app.dx.think_tool import _ThinkToolMixin
from embodiment.daemon.app.dx.threads import _ThreadsMixin
from embodiment.daemon.app.dx.todos import _TodosMixin
from embodiment.daemon.app.dx.tools import _ToolsMixin
from embodiment.daemon.app.dx.turn import _TurnMixin
from embodiment.daemon.app.dx.typed import _TypedMixin


class DaemonApp(
    _InitMixin,
    _SetupMixin,
    _RunsMixin,
    _ArrivalsMixin,
    _RecordMixin,
    _LifecycleMixin,
    _EarsMixin,
    _DeviceEarMixin,
    _CaptureMixin,
    _TurnMixin,
    _SeamsMixin,
    _SpokenMixin,
    _FillersMixin,
    _ThinkToolMixin,
    _TypedMixin,
    _ChatMixin,
    _PersonasMixin,
    _RolesMixin,
    _ModelsMixin,
    _RoutesMixin,
    _ToolsMixin,
    _LibraryMixin,
    _SettleMixin,
    _MeshMixin,
    _MeshReplyMixin,
    _MeshTurnMixin,
    _TodosMixin,
    _DrainMixin,
    _MemoryToolsMixin,
    _RecallMixin,
    _ThreadsMixin,
    _BargeMixin,
    _BargeHoldMixin,
    _DashboardMixin,
    _StatusMixin,
):
    """The wiring: one ear, one turn at a time, everything published."""
