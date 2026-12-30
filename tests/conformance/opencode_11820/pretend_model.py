"""Re-export shim for the moved shared pretend model.

The definition lives in ``tests.conformance.shared.pretend_model`` so every
conformance driver (opencode today, Pi later) imports one copy. Existing
imports of this module keep working unchanged.
"""

from tests.conformance.shared.pretend_model import *  # noqa: F401,F403
from tests.conformance.shared.pretend_model import (  # noqa: F401
    _Handler,
    PretendModel,
    conversation_key,
)
