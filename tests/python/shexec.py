"""Run one of the repo's scripts by path from a test.

POSIX executes a script through its shebang. On Windows CreateProcess cannot, so a file that starts with `#!`
(bin/orch, the .sh scripts) is run through Git's sh, which is what Git Bash and git hooks use there."""
import os
import shutil
import sys

SH = shutil.which("sh") or r"C:\Program Files\Git\usr\bin\sh.exe"


def argv(cmd):
    cmd = list(cmd)
    if os.name == "nt" and cmd and os.path.isfile(cmd[0]):
        with open(cmd[0], "rb") as fh:
            if fh.read(2) == b"#!":
                return [SH] + cmd
    return cmd


def readlink(path):
    """os.readlink; an absolute target comes back without the `\\\\?\\` prefix Windows stores (`\\\\?\\C:\\x` -> `C:\\x`)."""
    target = os.readlink(path)
    if os.name == "nt" and target.startswith("\\\\?\\") and not target.startswith("\\\\?\\UNC\\"):
        return target[4:]
    if os.name == "nt" and not os.path.isabs(target):
        return target.replace("\\", "/")                   # a relative link is stored with `\`; tests state it with `/`
    return target


def rmtree(path):
    """shutil.rmtree that also removes read-only files (git's objects are 0444: on Windows a read-only file cannot be
    unlinked). A missing path is fine."""
    import stat

    def retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if os.path.lexists(path):
        shutil.rmtree(path, **({"onexc": retry} if sys.version_info >= (3, 12) else {"onerror": retry}))
