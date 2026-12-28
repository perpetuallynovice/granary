# Privacy: who gets to see what

The app runs on your computer and keeps your data there. There is no account to create, no
server of ours, no statistics and no advertising. Nothing reaches us, because there is no
"us" on the other end.

Some things do leave your computer when you use them. This page lists all of them.

## The list

| Who | What the app sends | What comes back, or what they see | When |
| --- | --- | --- | --- |
| **This computer** | Nothing | Everything: transactions, balances, notes, names, places | Always |
| **SimpleFIN** (if you connect it) | To connect: the one-time code in the setup token. Then its own access address, which holds a password that only works there; the version of its language; the first and sometimes the last date; and whether only balances are wanted | **SimpleFIN sees the transactions and balances of every account you connected there, also those you do not link in the app**, because it fetches them from the bank | When you press Sync, Connect or Show accounts; when the app opens; once a day if you turned the daily sync on; when you type a command in Terminal that saves a sample or checks a month |
| **Enable Banking** (if you connect it) | A signed pass that proves the request is yours; the bank's name and country; what is asked for (balances and transactions) and until when; a return address and a random check code; the bank's one-time code; the account ids it gave out; dates; and marks to turn a page | **Enable Banking sees the transactions and balances of every account you gave permission for**, because it fetches them from the bank | The same, and when you log in to a bank |
| **Frankfurter** (exchange rates) | Currency codes and the first and last date it needs. The dates come from your transactions and balances | Exchange rates | When you press "Get exchange rates" or choose another currency, after you load a file, and after a sync, if a rate is missing |
| **Nominatim** (OpenStreetMap, place names) | The place name you typed, or an airport's three-letter code | Places with that name, and where they are | When you press the button to look a place up |
| **Claude** (Anthropic, only if you add the app to the Claude app) | Description, amount, currency, country, your notes as you wrote them, place name, date and a row number, for rows waiting for a category and for similar rows, and your list of categories | Suggestions for categories | While you ask Claude for it in the Claude app |

All of them also see the internet address of your computer, as every website does. All but
Claude are told the app's name with each request.

## What the app never sends

- Your bank password. You type it on your bank's own page, or at SimpleFIN, never here.
- To Frankfurter and Nominatim: an amount, a description, an account or a name.
- To Claude: account names, who owns an account, names of people, balances or investments.
  **Notes are the exception to watch.** Claude reads a note exactly as you wrote it. If you
  write a name or something private into a note, Claude sees it.

The pages themselves load nothing from the internet. Fonts, the map and the charts are part
of the app.

## What lies on your computer

- **The database is not encrypted.** It is one file, `data/finance.db`, with copies in
  `data/backups/`. Whoever can open your files can read it. So **turn on FileVault** (System
  Settings, Privacy & Security): it encrypts the whole disk while the computer is off.
- Files you download from a bank stay where you saved them until you delete them.
- **Keep the app's folder out of iCloud Drive, Dropbox and the like.** They would copy your
  database to their servers. On a Mac, the Desktop and Documents folders may be in iCloud.
- **Secrets** (SimpleFIN's access address, the key for Enable Banking) are in a folder of their
  own, `~/.granary/secrets/`, which only your user account can read. They are never in
  the database, in a backup or in an error message.
- Only this computer can open the app's pages. Anybody who sits at it while you are logged in
  can open them too: the app has no password.
- The Claude app keeps its own log files on this Mac, in `~/Library/Logs/Claude/`. They can
  hold what Claude was shown.
- The account numbers and holders' names in Enable Banking's replies are not stored. The text
  of a transaction can still hold a name or a number, because the bank wrote it there.

## Stopping it

- **One account**: turn off its automatic sync, or unlink it, under Data Management,
  Connections.
- **The daily sync**: `.venv/bin/python -m finance.sync remove-daily`.
- **SimpleFIN**: remove the app's access on SimpleFIN's site, and the bank connections with it.
- **Enable Banking**: end the permission at your bank or at Enable Banking. It also ends by
  itself after 180 days at most.
- **Claude**: take the entry out of the Claude app's settings (`mcp_server/SETUP.md`).
- **Everything**: delete the app's folder and the secrets folder.

If somebody may have seen a secret, make it useless at the service first, then connect again.

## When this list changes

A new source outside this computer needs a line here and a dated note in `docs/DESIGN.md`
before it is built. The rules behind this page are in `.specify/memory/constitution.md`,
under PRIVACY.
