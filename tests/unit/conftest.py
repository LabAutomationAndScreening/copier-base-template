import sys
from pathlib import Path

from .vcrpy_fixtures import pytest_fixture_setup  # noqa: F401 # this is a hook pytest only finds in conftest scope
from .vcrpy_fixtures import pytest_recording_configure  # noqa: F401 # this is configuration we need in conftest scope
from .vcrpy_fixtures import pytest_runtest_call  # noqa: F401 # this is a hook pytest only finds in conftest scope
from .vcrpy_fixtures import vcr_config  # noqa: F401 # this is an autouse fixture

# The scripts the taskfiles run live outside any package, so their tests import them from their folder.
sys.path.insert(0, str(Path(__file__).parents[2] / ".config" / "taskfiles" / "scripts"))
