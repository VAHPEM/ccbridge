"""A task's record for the measuring tools: through `tasks.Task` (files or tables, as config `store` says) when its folder is in this ccbridge
home; plain files for one of another home (records brought over from another machine), which no database of this one knows."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from ccbridge import config, tasks  # noqa: E402


def _here(folder):
    return tasks.on() and folder.resolve().parent == config.tasks_dir().resolve()


def data(folder):
    """What task.json says, {} when there is none."""
    folder = pathlib.Path(folder)
    if _here(folder):
        return tasks.Task(folder).data
    try:
        d = json.loads((folder / "task.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def text(folder, name):
    """spec.md, checklist.md, decisions.md ...; "" when there is none."""
    folder = pathlib.Path(folder)
    if _here(folder):
        return tasks.Task(folder).read(name)
    try:
        return (folder / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
