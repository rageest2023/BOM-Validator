"""Starts the BOM validator that is bundled with this skill."""

import sys
from pathlib import Path

if sys.version_info < (3, 11):  # noqa: UP036 - the sandbox may be older
    sys.exit("The validator needs Python 3.11 or later. Follow references/instructions.md instead.")
sys.path.insert(0, str(Path(__file__).parent))
sys.dont_write_bytecode = True
try:
    from bom_validator.cli import main
except ImportError as exc:
    sys.exit(f"The Python package {exc.name} is missing here. Follow references/instructions.md instead.")
sys.exit(main())
