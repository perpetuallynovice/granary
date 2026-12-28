"""The macOS scheduled job that syncs while the app is closed.

Two terms for a beginner:

* *launchd* is macOS's scheduler. A "launch agent" is a small settings file
  (a `.plist`) in `~/Library/LaunchAgents/` that tells launchd to run a program
  at certain times. launchd also runs a calendar job that was missed while the
  Mac slept as soon as it wakes (several missed runs become one).
* *TCC* ("Transparency, Consent and Control") is macOS's privacy protection.
  It can stop a background job from reading `~/Desktop`, where this project and
  its database live. If that happens the job never starts, so the Sync & upload page
  warns when the installed job has not recorded a run for 36 hours (see
  `status.py`). The fixes, in order of preference: give the real Python binary
  "Full Disk Access" in System Settings (`install` returns which binary), or
  move the project out of the Desktop.

There is NO log file: the job's output goes to `/dev/null` (the bin that
swallows everything). The constitution says the job touches nothing but the
database and the secrets folder; the run record in the database is the log.

The job runs `python -m finance.sync run --started-by daily` (see
`__main__.py`). `launchctl` is called with fixed argument lists, never through
a shell, and tests replace `subprocess.run`.
"""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from finance.app_name import DAILY_JOB_LABEL

DAILY_SYNC_HOUR = 6
DAILY_SYNC_MINUTE = 30
DISCARD_OUTPUT = "/dev/null"

# Where launchd looks for a user's launch agents. Tests point this elsewhere.
LAUNCH_AGENTS_FOLDER = Path.home() / "Library" / "LaunchAgents"

PROJECT_FOLDER = Path(__file__).resolve().parents[2]


def job_file_path() -> Path:
    """Say where the job's settings file lives.

    Returns:
        The `.plist` path inside the launch agents folder.
    """
    return LAUNCH_AGENTS_FOLDER / f"{DAILY_JOB_LABEL}.plist"


def job_settings(python_path: Path, project_folder: Path, database_path: Path) -> dict:
    """Build the job's settings (pure: touches no file).

    Args:
        python_path: The absolute path of the Python that runs the sync.
        project_folder: The absolute project folder (the job's working folder).
        database_path: The absolute database path.

    Returns:
        The settings dictionary that `plistlib` writes.
    """
    return {
        "Label": DAILY_JOB_LABEL,
        "ProgramArguments": [
            str(python_path),
            "-m",
            "finance.sync",
            "run",
            "--started-by",
            "daily",
            "--database",
            str(database_path),
        ],
        "WorkingDirectory": str(project_folder),
        "StartCalendarInterval": {"Hour": DAILY_SYNC_HOUR, "Minute": DAILY_SYNC_MINUTE},
        "StandardOutPath": DISCARD_OUTPUT,
        "StandardErrorPath": DISCARD_OUTPUT,
        "RunAtLoad": False,
    }


def _run_launchctl(arguments: list[str]) -> None:
    """Run one `launchctl` command (no shell), ignoring a failure.

    Args:
        arguments: The words after `launchctl`.
    """
    subprocess.run(["launchctl", *arguments], check=False, capture_output=True)


def install(database_path: Path) -> Path:
    """Write the job file and load it into launchd.

    Args:
        database_path: The database the job should sync into.

    Returns:
        The real Python binary (the venv's link, followed to the file it
        points at). macOS ties a permission to that one binary, so this is the
        one to allow in Full Disk Access if the job is blocked.
    """
    settings = job_settings(
        Path(sys.executable).absolute(), PROJECT_FOLDER, database_path.resolve()
    )
    path = job_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as job_file:
        plistlib.dump(settings, job_file)

    # Unload any older copy first (it is fine if there is none), then load.
    domain = f"gui/{os.getuid()}"
    _run_launchctl(["bootout", f"{domain}/{DAILY_JOB_LABEL}"])
    _run_launchctl(["bootstrap", domain, str(path)])
    return Path(sys.executable).resolve()


def remove() -> None:
    """Unload the job from launchd and delete its file."""
    _run_launchctl(["bootout", f"gui/{os.getuid()}/{DAILY_JOB_LABEL}"])
    job_file_path().unlink(missing_ok=True)


def is_installed() -> bool:
    """Say whether the job file exists.

    Returns:
        True if `install` has been run and `remove` has not.
    """
    return job_file_path().exists()
