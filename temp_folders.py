"""A projects folder in the system's temp folder is a test's leftover (P531).

A test once saved ``/tmp/tmp_fo9ios5/EnsembleProjects`` as the live hub's
projects folder, and new projects went under /tmp. The hub now refuses such a
folder when it is saved and ignores it when it is read.

A temp folder is the one Python uses (``tempfile.gettempdir()``), the ones
TMPDIR / TEMP / TMP name, and the usual places on each system: /tmp and
/var/tmp, macOS's /var/folders (and their /private twins), Windows'
%LOCALAPPDATA%\\Temp and %SystemRoot%\\Temp. Windows keeps its temp folder
inside the person's home, so being in the home does not make a folder fine;
only a home that is itself in a temp folder (a test's throwaway home) makes
the folders in it fine.
"""
import ntpath
import os
import tempfile

_POSIX_PLACES = ("/tmp", "/var/tmp", "/var/folders", "/private/tmp",
                 "/private/var/tmp", "/private/var/folders")


def temp_roots(environ=None, pathmod=None) -> list:
    """The temp folders of this system, as written (not yet normalised)."""
    env = os.environ if environ is None else environ
    pathmod = pathmod or os.path
    roots = []
    if pathmod is os.path:
        roots.append(tempfile.gettempdir())
    for key in ("TMPDIR", "TEMP", "TMP"):
        if env.get(key):
            roots.append(env[key])
    if pathmod is ntpath:
        for key in ("LOCALAPPDATA", "SystemRoot", "WINDIR"):
            if env.get(key):
                roots.append(ntpath.join(env[key], "Temp"))
    else:
        roots.extend(_POSIX_PLACES)
    return roots


def _norm(path: str, pathmod) -> str:
    path = pathmod.expanduser(str(path))
    if pathmod is os.path:
        path = os.path.realpath(path)       # macOS: /var is /private/var
    return pathmod.normcase(pathmod.normpath(path))


def _within(child: str, parent: str, pathmod) -> bool:
    try:
        return pathmod.commonpath([child, parent]) == parent
    except ValueError:              # another drive, or a relative path
        return False


def temp_folder_of(path, home=None, roots=None, environ=None, pathmod=None) -> str:
    """The temp folder ``path`` is in, or "" when it is not in one (or is
    inside ``home`` while that home is itself a throwaway in a temp folder)."""
    pathmod = pathmod or os.path
    if not path:
        return ""
    if home is None:
        home = os.path.expanduser("~")
    p = _norm(path, pathmod)
    h = _norm(home, pathmod) if home else ""
    found = []
    for raw in (temp_roots(environ, pathmod) if roots is None else roots):
        r = _norm(raw, pathmod) if raw else ""
        if r and pathmod.dirname(r) != r:    # "/" or "C:\" is never a temp folder
            found.append((raw, r))
    if h and _within(p, h, pathmod) and any(_within(h, r, pathmod) for _, r in found):
        return ""                            # a throwaway home's own folders
    for raw, r in found:
        if _within(p, r, pathmod):
            return str(raw)
    return ""


TEMP_REFUSAL = ("That folder is inside the system's temporary folder ({temp}), which "
                "the system empties. Choose a folder in your home or on a drive you keep.")


def projects_root_problem(path, home=None, environ=None) -> str:
    """Why a saved projects folder is not used: in a temp folder, or not
    there; "" when it is fine (an empty value is the default, always fine)."""
    if not path:
        return ""
    temp = temp_folder_of(path, home=home, environ=environ)
    if temp:
        return f"it is inside the temporary folder {temp}"
    try:
        if not os.path.isdir(path):
            return "the folder does not exist"
    except OSError:
        return "the folder cannot be read"
    return ""
