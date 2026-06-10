"""Engine adapter plugins (PLAN.md §5).

Built-in adapters are registered here; external ones can register through the
`longhornflow.adapters` entry-point group (PLAN.md §5.1).
"""

from longhornflow.adapters.base import (  # noqa: F401
    AdapterError,
    AdapterRegistry,
    MetricSpec,
    StageContext,
    ToolAdapter,
)
from longhornflow.adapters.core import CoreAdapter
from longhornflow.adapters.genus import GenusAdapter
from longhornflow.adapters.innovus import InnovusAdapter
from longhornflow.adapters.jaspergold import JasperGoldAdapter
from longhornflow.adapters.pegasus import PegasusAdapter
from longhornflow.adapters.quantus import QuantusAdapter
from longhornflow.adapters.tempus import TempusAdapter
from longhornflow.adapters.voltus import VoltusAdapter

for _cls in (
    CoreAdapter,
    GenusAdapter,
    InnovusAdapter,
    TempusAdapter,
    QuantusAdapter,
    VoltusAdapter,
    PegasusAdapter,
    JasperGoldAdapter,
):
    AdapterRegistry.register(_cls())


def load_entry_point_adapters() -> None:
    """Discover third-party adapters via the `longhornflow.adapters` entry-point group."""
    from importlib.metadata import entry_points

    for ep in entry_points(group="longhornflow.adapters"):
        obj = ep.load()
        AdapterRegistry.register(obj() if isinstance(obj, type) else obj)
