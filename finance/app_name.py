"""The app's name, in the five forms the code uses.

Everything that shows or sends the name reads it here, so another name is one small
change. This file imports nothing, so every other module may use it.

Changing a value here is not all that a new name needs:

* **The secrets folder has to be moved by hand.** After `SECRETS_FOLDER_NAME` changes,
  the app looks in the new folder, finds nothing, and every bank connection seems to be
  gone. Rename the old folder in the home folder to the new name first.
* **The daily job has to be installed again.** macOS knows the job by its label. Remove
  it with the old label (`python -m finance.sync remove-daily`), change the label, and
  install it again. Otherwise the old job keeps running beside the new one.
* **A few files outside Python hold the name as well**, because they cannot read this
  one. `tests/test_app_name.py` lists them, and fails until they say the same.
* **The Claude app** knows the MCP server by the name in its own settings file. See
  `mcp_server/SETUP.md`.
"""

# What people see: the menu, the browser tab and messages.
APP_TITLE = "Granary"

# The folder in the home folder that holds the secrets. The dot in front makes Finder
# leave it out.
SECRETS_FOLDER_NAME = ".granary"

# The name macOS's scheduler knows the daily job by. By custom it starts like a web
# address read backwards, so that no two programs use the same one.
DAILY_JOB_LABEL = "com.granary.daily-sync"

# How the app introduces itself to the web services it asks.
USER_AGENT = "granary-app"

# The name the Claude app is told by the local MCP server.
MCP_SERVER_NAME = "Granary"
