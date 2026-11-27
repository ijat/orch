"""orchlib — the `orch` command's code (Python >= 3.9, standard library only)."""
import os

__version__ = "0.1.0"

if os.name == "nt":
    # Windows' CreateProcess (and shutil.which) look in the current directory before PATH: a cloned repository with a
    # git.exe, sh.bat or ps.exe at its root would run as orch's `git` / `sh`. This switch turns the cwd lookup off for
    # this process and for every child it starts; set before any import that spawns.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
