import sys
from pathlib import Path

# The scripts the taskfiles run live outside any package, so their tests import them from their folder.
sys.path.insert(0, str(Path(__file__).parents[2] / ".config" / "taskfiles" / "scripts"))
