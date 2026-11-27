"""orchlib — the `orch` command's code (Python >= 3.9, standard library only)."""
import os

__version__ = "0.1.0"

if os.name == "nt":
    # Windows' CreateProcess looks in the current directory before PATH: a cloned repository with a git.exe, sh.bat or
    # ps.exe at its root would run as orch's `git` / `sh`. This switch turns that lookup off for this process and for
    # every child it starts; set before any import that spawns. shutil.which() reads it only from Python 3.12: orch's
    # own lookups by name go through paths.which(), which never searches the cwd.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
