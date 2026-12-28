"""The local MCP server that lets the Claude app suggest categories.

What this folder is: an *MCP server* is a small program the Claude app starts
on your own computer so Claude can call a few functions in it (called
*tools*). This one is started by the Claude app (see `SETUP.md`), talks to it
over *stdio* (the program's standard input and output, a pipe between the two
programs), and never listens on the network. Nothing in the finance app starts
it, and it never runs on a timer: it exists only while the user uses it from the
Claude app.

How it fits the app: like `app/`, this folder only passes requests along.
Every tool opens the database, calls ONE function in
`finance/claude_suggestions.py`, and returns the result as plain data. There is
no SQL and no money logic here.

The privacy rule (constitution, PRIVACY): whatever a tool returns is sent to
Anthropic, so only these fields are ever shown: description, amount, currency,
country, notes, place name and date (plus the category list and a row id). Never
account names or numbers, people, balances, or anything from investments. The
only thing Claude can write is a category suggestion, which never changes a
choice made by hand.

Files: `server.py` (the tools and start-up), `instructions.py` (the text Claude
is given), `__main__.py` (so `python -m mcp_server` works) and `SETUP.md`
(how to add it to the Claude app).
"""
