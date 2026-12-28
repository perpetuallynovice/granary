# Letting the Claude app suggest categories

This folder holds a small program (an **MCP server**) that the Claude app can
start on your own computer. Once it is added, you can ask Claude to look at the
rows waiting on the **Review** page and suggest a category for each. Claude can
**only** read a few fields of those rows and save a *suggestion*; it can never
change a choice you made by hand.

It takes about 10 minutes the first time.

## Add it to the Claude app

1. **Quit the Claude app** completely (Claude menu → Quit).
2. Open a new Claude window later, but first find the settings file. In the
   Claude app choose **Claude → Settings → Developer → Edit Config**. That
   opens the folder holding `claude_desktop_config.json`
   (`~/Library/Application Support/Claude/`). Open that file in any text editor.
3. Inside `"mcpServers"` (next to any entry already there; create the
   `"mcpServers"` section if it is missing), add this entry. Replace
   `<project folder>` with the full path of the folder that holds the app. In
   Terminal, `pwd` prints it when you are in that folder:

   ```json
   "granary": {
     "command": "<project folder>/.venv/bin/python",
     "args": ["-m", "mcp_server"],
     "env": {
       "PYTHONPATH": "<project folder>"
     }
   }
   ```

   Commas matter in this file: put a comma after the entry before it.
4. Save the file. **Start the finance app once** (`.venv/bin/python -m app.main`), so it
   brings the database up to date, then close it.
5. **Open the Claude app again.** In a new chat, open the tools menu: you should
   see **granary** with four tools (`list_waiting_rows`,
   `get_row_context`, `list_categories`, `save_suggestion`).

## Try it

In a new chat, ask: *"Categorize my pending transactions."*

The first time Claude uses each tool, the app asks permission. **Allow** lets it
run that tool (for this chat, or always, as you choose). Claude then reads the
waiting rows, may look at nearby rows for context, and saves a suggestion for
each one.

Back in the finance app, refresh the **Review** page:

- Rows Claude knows leave the **Waiting** list and count under Claude's
  category (the **Transactions** page says `Claude` under "Category from").
- Rows Claude was unsure of stay, with Claude's category in the **Suggestion**
  column. The arrow at the right end of a row opens it: there Claude says what it
  thinks the business is, and how it decided. Tick rows and press **Accept ticked
  suggestions**, or press **Review Mode** to decide them one at a time.
- Tick **Show what Claude decided on its own** to see the rows it settled.

## After an update of the finance app

**Start the finance app once**, so it brings the database up to date. Then **quit the
Claude app and open it again**; until then it still uses the old tools.

## Check it from a terminal (no Claude needed)

```bash
cd "<project folder>"
source .venv/bin/activate
python -m mcp_server --check
```

It prints the tool names, how many rows are waiting (with one example row), and
how many categories there are. It sends nothing anywhere.

## If Claude says the server failed to start

The server prints one of two messages (Claude shows them in its log):

- *"The finance database was not found…"*: the file `data/finance.db` is
  missing. Start the finance app once so it creates it.
- *"This database was made by an older version of the app…"*: this version cannot open
  it, and nothing was changed. If it is an update behind, start the finance app once and
  reopen Claude. If the app shows the same sentence, only the version that made the
  database can open it.

## Take it out again

Delete the `"granary"` entry from `claude_desktop_config.json` and
restart the Claude app. The finance app works exactly as before; suggestions
Claude already saved stay in the database and still show on the Review page.

## Privacy: what Claude sees

- Claude sees only these fields of a row: **description, amount, currency,
  country, notes, place name and date**, plus the category list and an id so it
  can save. Notes are shown as you wrote them, so what you write in a note, Claude
  can read. It never sees account names or numbers, who owns an account,
  balances, or anything from investments.
- Claude is shown waiting rows, and, for context, already-categorized rows
  from the same merchant, the same day, or the same place within a week. It is
  never shown your wider history.
- **Whatever the tools show Claude is sent to Anthropic**, as part of your
  chat. That is why you start it yourself and can remove it at any time.
- The server runs only while the Claude app has it open. It never starts on its
  own, never runs on a timer, and makes no internet connection of its own.
- The Claude app keeps its own log files of tool calls in
  `~/Library/Logs/Claude/` on this Mac. They can include what the tools
  returned. They stay on your computer and are never part of the project (never
  commit them).
