"""The drag-and-drop box for bank CSV files, and reading what it sends.

Key idea for a beginner: `dcc.Upload` hands a callback the dropped file as
one long piece of text such as `data:text/csv;base64,AAAA...`. *Base64* is a
way of writing any bytes (even a file with odd characters) using only plain
letters and digits, so the browser can pass a file as text. `decode_upload`
turns that text back into the file's exact bytes, which the existing loader
(`finance.uploads.load_upload`) reads. Parsing, duplicates, and pending rows
are all the loader's job, not ours.
"""

import base64
import binascii

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import deleted_view
from app.components.messages import count_text, success_alert
from finance import category_jobs, uploads

# A year of bank rows is far smaller than this.
MAX_UPLOAD_BYTES = 10_000_000
CSV_SUFFIX = ".csv"
BASE64_MARKER = "base64,"

ONLY_CSV_MESSAGE = "Only CSV files can be loaded (the file name must end in .csv)."
BROKEN_FILE_MESSAGE = "The file could not be read. Try dropping it again."


# Where the Possible duplicates page lives (see app/pages/duplicates.py).
DUPLICATES_PATH = "/possible-duplicates"


def build_upload_area(component_id: str) -> dcc.Upload:
    """Build the drag-and-drop box.

    Args:
        component_id: The component ID, so a callback can read the file.

    Returns:
        The upload component (CSV only, one file at a time).
    """
    return dcc.Upload(
        id=component_id,
        children=html.Div("Drop the file here, or click to choose"),
        accept=CSV_SUFFIX,
        max_size=MAX_UPLOAD_BYTES,
        multiple=False,
        # The look comes from class names, not inline colors (see `fern.css`).
        className="fern-drop-area p-4 text-center my-3",
    )


def decode_upload(file_name: str | None, contents: str | None) -> bytes:
    """Turn what `dcc.Upload` sent back into the file's bytes.

    Args:
        file_name: The dropped file's name.
        contents: The `data:...;base64,...` text.

    Returns:
        The exact bytes of the file.

    Raises:
        ValueError: With a plain message if the name does not end in `.csv`
            or the contents cannot be read.
    """
    if file_name is None or not file_name.lower().endswith(CSV_SUFFIX):
        raise ValueError(ONLY_CSV_MESSAGE)
    if contents is None or BASE64_MARKER not in contents:
        raise ValueError(BROKEN_FILE_MESSAGE)

    # Everything after "base64," is the file; before it is a label.
    encoded_text = contents.split(BASE64_MARKER, 1)[1]
    try:
        return base64.b64decode(encoded_text, validate=True)
    except binascii.Error as error:
        raise ValueError(BROKEN_FILE_MESSAGE) from error


def upload_summary(result: uploads.LoadResult) -> str:
    """Describe what a finished upload did.

    Args:
        result: What the loader returned.

    Returns:
        For example `Added 41 rows. Skipped 12 duplicates. Left out 2 pending
        rows.`, followed by a sentence about transfers when any were found and
        what the category jobs did.
    """
    added = count_text(result.rows_added, "row", "rows")
    duplicates = count_text(result.duplicates_skipped, "duplicate", "duplicates")
    pending = count_text(result.pending_skipped, "pending row", "pending rows")
    summary = f"Added {added}. Skipped {duplicates}. Left out {pending}."
    transfer_text = transfer_sentence(result.transfers_found, result.transfer_choices)
    if transfer_text:
        summary += " " + transfer_text
    jobs_text = jobs_sentence(result.job_results)
    if jobs_text:
        summary += " " + jobs_text
    return summary


def loaded_alert(result: uploads.LoadResult) -> dbc.Alert:
    """Say what a finished upload did, and which rows it left out as deleted.

    Args:
        result: What the loader returned.

    Returns:
        The success message, with a link when rows look like deleted ones.
    """
    summary = upload_summary(result)
    if not result.left_out_as_deleted:
        return success_alert(summary)
    # The message holds a link, which is a component, not plain text.
    left_out = deleted_view.left_out_message(result.left_out_as_deleted)
    return dbc.Alert(
        [f"{summary} ", *left_out], color=theme.SUCCESS_COLOR, dismissable=True
    )


def duplicates_alert(count: int) -> dbc.Alert:
    """Warn that an upload or sync left some rows out as possible duplicates.

    Args:
        count: How many rows were marked (above 0).

    Returns:
        A warning alert with a link to the Possible duplicates page.
    """
    rows = count_text(count, "row was", "rows were")
    # Built here (not with `warning_alert`) because the message holds a link,
    # which is a component, not plain text.
    return dbc.Alert(
        [
            f"{rows} left out as possible duplicates. ",
            dcc.Link("Check them on the Duplicates page", href=DUPLICATES_PATH),
        ],
        color=theme.WARNING_COLOR,
        dismissable=True,
    )


def jobs_sentence(results: category_jobs.JobResults | None) -> str:
    """Describe what the two category jobs did after an upload.

    Args:
        results: The jobs' results, or None when they did not run.

    Returns:
        For example `Shop memory filled in 3 categories. 9 monthly charges found.`
        A failed job is named, with the assurance that the rows are stored. Counts
        only, never bank data; an empty string when the jobs did not run.
    """
    if results is None:
        return ""
    if results.remembered_count is None:
        memory_text = "Shop memory failed, but your rows are stored."
    else:
        categories = count_text(results.remembered_count, "category", "categories")
        memory_text = f"Shop memory filled in {categories}."
    if results.monthly_count is None:
        monthly_text = (
            "The search for monthly charges failed, but your rows are stored."
        )
    else:
        charges = count_text(results.monthly_count, "monthly charge", "monthly charges")
        monthly_text = f"{charges} found."
    return f"{memory_text} {monthly_text}"


def transfer_sentence(transfers_found: int, transfer_choices: int) -> str:
    """Describe the transfers an upload found, if any.

    Args:
        transfers_found: Pairs applied automatically.
        transfer_choices: Possible transfers waiting for a choice.

    Returns:
        For example `2 transfers found; 1 needs your choice on the Transfers
        page.`, or an empty string when both counts are 0.
    """
    found = count_text(transfers_found, "transfer", "transfers")
    if transfers_found and transfer_choices:
        return (
            f"{found} found; {transfer_choices} needs your choice "
            "on the Transfers page."
        )
    if transfers_found:
        return f"{found} found."
    if transfer_choices:
        return f"{transfer_choices} needs your choice on the Transfers page."
    return ""
