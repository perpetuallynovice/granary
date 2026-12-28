"""The steps that run after new rows are stored, or after a row comes back.

When rows are stored (from a CSV file or from a bank sync), two things must be
refreshed, in this order, because the second one reads what the first one found:

1. look for transfers between our own accounts (`transfers.detect_transfers`);
2. run the category jobs, which find monthly charges and fill in the categories
   of known shops (`category_jobs.run_jobs`).

An error in a category job is recorded and shown as a warning in the app; it never
makes the upload or the sync look as if it had failed.

A row that comes back after "Not a duplicate (keep both)" needs the same
refresh, as if it had just arrived. Three callers need the same steps in the
same order, so they live here once. This is a separate small module (and not
part of `uploads.py`) so `duplicates.py` can use it without a circular import:
`uploads.py` imports `duplicates.py`, so `duplicates.py` must not import
`uploads.py`.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import category_jobs, transfers


@dataclass(frozen=True)
class FollowUpResult:
    """What the follow-up steps found.

    Attributes:
        transfers_found: How many transfers between our own accounts were
            paired automatically.
        transfer_choices: How many possible transfers now wait for the user's
            choice on the Transfers page.
        job_results: What the two category jobs did.
    """

    transfers_found: int
    transfer_choices: int
    job_results: category_jobs.JobResults


def run_follow_up_steps(
    connection: sqlite3.Connection, now: datetime.datetime
) -> FollowUpResult:
    """Run the follow-up steps, in order, on the stored rows.

    Args:
        connection: An open connection from `db.connect()`. The rows to look
            at must already be stored.
        now: The time to record for anything the steps save.

    Returns:
        The counts the Upload page reports.
    """
    # Transfers come first: detection needs to see the new rows, and the category
    # jobs must leave a newly paired transfer out.
    detection = transfers.detect_transfers(connection, now=now)

    job_results = category_jobs.run_jobs(connection, now)
    return FollowUpResult(
        transfers_found=detection.pairs_added,
        transfer_choices=detection.choices_waiting,
        job_results=job_results,
    )
