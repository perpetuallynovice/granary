# Setting up

From an empty folder to the open app, then banks, backups and what to do when something does
not work. The commands are typed in **Terminal** (press Cmd+Space, type "Terminal"). Copy one
line at a time and press Return.

## 1. Install

**Python 3.14.** Ask which one you have:

    python3.14 --version

If the answer is not "Python 3.14" and a number, install it from
[python.org](https://www.python.org/downloads/macos/), then open a new Terminal window.

**The app.** Put its folder where no cloud service copies it. The Desktop and Documents folders
can be part of iCloud Drive, and macOS keeps background jobs out of them, so a folder of its
own in your home folder is best. Download the code with the green "Code" button on the
repository's page ("Download ZIP") and unpack it there, or use `git clone`. Then go into the
folder. Type `cd` and a space, drag the folder from Finder into the Terminal window, and press
Return:

    cd <project folder>

**Its packages.** The first line makes a private place for them inside the folder (a *virtual
environment*). The second fills it. It takes a few minutes and may say nothing meanwhile:

    python3.14 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt

## 2. Try it with invented data

    .venv/bin/python tools/try_app.py

It prints an address. Open it in the browser and click around: everybody and every amount is
invented. Ctrl+C in Terminal stops it and throws everything away.

## 3. Start it with your own data

    .venv/bin/python -m app.main

Open <http://127.0.0.1:8050>. The app runs as long as this Terminal window is open; Ctrl+C
stops it. The next time, only the `cd` line and this line are needed.

The first start makes an empty database, `data/finance.db`, and the start page asks for three
things:

1. **Your name.** Other people can be added later under Settings.
2. **Your first account**: a name, its bank and its currency. Choose its **CSV format**, too.
   That is the layout of the bank's file. Without it the account takes typed entries only.
3. **Your transactions.** Download a file from your bank's website as CSV and load it under
   Data Management. The app reads CSV only, not Excel. If your bank gave you an Excel
   file, look for another choice there: saving it as CSV yourself often changes long numbers
   and dates, and the app then refuses the file.

If something else on your Mac uses the same address, choose another number:

    .venv/bin/python -m app.main --port 8051

**Turn on FileVault** (System Settings, Privacy & Security). The database is not encrypted.
[PRIVACY.md](PRIVACY.md) says what else to know.

### Bring your own categories (optional)

The category list and the rules for shops are edited in the app. To begin with lists you
already have, save them as two CSV files:

- `data/categories.csv` with the first line `parent,category,meaning`
- `data/merchant_policies.csv` with the first line `pattern,category,review,note`, where
  `review` is `yes` or `no`

Then run this once, and again only to add what is missing:

    .venv/bin/python -m finance.category_load

## 4. Let new transactions come by themselves (optional)

Read [PRIVACY.md](PRIVACY.md) first: the service you use sees your transactions and balances.
Neither service ever gives the app your bank password.

**Load a file for the account before you connect it.** The app stores synced rows only after
at least three of them match rows from the file, so that money out never counts as money in.
Until then the account says that it is waiting. Load a file that reaches up to about today.

### SimpleFIN

SimpleFIN Bridge costs 1.50 US dollars a month or 15 a year, plus tax (looked up on
2026-12-28). Look for your bank on its site before you pay.

1. Sign up at <https://beta-bridge.simplefin.org> and connect your banks there.
2. Make a new app connection there and copy its **setup token**. It works once.
3. In the app, open Data Management, Connections. Paste the token under SimpleFIN and press
   Connect.
4. Press "Show SimpleFIN accounts" and link each one to its account in the app.
5. Open "Sync & upload" and press "Sync now".

SimpleFIN expects at most 24 requests a day and can switch off an app that asks more often. The
app counts its requests and stops in time.

### Enable Banking

**The app offers banks in Germany and Austria** for now, though Enable Banking reaches more
countries. The service is made for companies, but it
also lets you use it for your own accounts, not commercially, without a contract. Its site
calls that "restricted mode" and names no price for it (looked up on 2026-12-28).

1. Sign up at <https://enablebanking.com/sign-in/> with your email address.
2. Register an application there. Choose **Production**, let the browser make the key, and
   give this return address:

       https://localhost/enable-banking

   If the site refuses it, use `https://127.0.0.1/enable-banking`. It also asks for a
   description, an email address and links to a privacy policy and terms. For your own
   accounts they are not checked, says Enable Banking.
3. The browser downloads the key, a file whose name ends in `.pem`. Keep that name: it is the
   application's number.
4. Press "Activate by linking accounts" there and link each account you want to see. Only
   these can be read later.
5. Save the key for the app. Type the line up to the space, then drag the file into Terminal:

       .venv/bin/python -m finance.sync enable-banking-save-key <key file>

   It asks for the application's number: paste the file's name without `.pem`. Nothing appears
   while you paste. When it says that the key is saved, delete the downloaded file and empty
   the Trash.
6. In the app, open Data Management, Connections. Choose the country, press "Show banks",
   choose your bank and press "Start bank login".
7. Log in on the bank's page. At the end the browser shows a page it cannot open. That is
   expected. Copy the whole address from the address bar, paste it into the app and press
   "Finish".
8. Link each account. Then open "Sync & upload" and press "Sync now".

The permission lasts 180 days at most. The app warns 14 days before it ends; "Renew
permission" starts the login again.

**Before you trust a bank nobody has tried**, look at what the app reads from it. The first
line saves a reply in `data/bank-files/`, the second says in counts what the app makes of it:

    .venv/bin/python -m finance.sync enable-banking-save-sample
    .venv/bin/python -m finance.sync enable-banking-check-sample <saved file>

### Daily job

The app syncs when it opens. To sync every morning at 6:30 as well, also while the app is
closed:

    .venv/bin/python -m finance.sync install-daily

If the Mac sleeps then, the job runs when it wakes. To turn it off:

    .venv/bin/python -m finance.sync remove-daily

There is no log file; the app shows each run. If it warns that the daily job has not run,
macOS probably keeps the job out of the folder. Move the app's folder out of Desktop,
Documents and Downloads and install the job again. Or give the Python program that
`install-daily` printed "Full Disk Access" in System Settings, Privacy & Security.

After moving the folder, make the virtual environment again (delete `.venv`, then the two lines
in step 1) and install the job again.

## 5. Backups

    .venv/bin/python -m finance.backup

This saves a copy in `data/backups/`. **Never copy the database file by hand while the app
runs**: the copy can be incomplete. A backup on the same disk does not help when the disk
breaks, so put a copy on another disk now and then, best an encrypted one. Backups hold no
secrets; after a move to a new Mac you connect the banks again.

To go back to a backup, stop the app first:

    .venv/bin/python -m finance.backup --restore data/backups/<file>

The app saves a copy of today's database before it replaces it. It asks
before it goes on.

## 6. Update

Make a backup, stop the app, then get the new code. With `git clone` that is `git pull`. Then
install the packages again (the last line of step 1) and start the app. It brings the database
up to date by itself.

With a ZIP file, unpack the new one and move your `data` folder into it. The new folder has no
packages yet, so go into it with `cd` and type both lines under "Its packages" in step 1. If
you use the daily job, install it again, because it still starts the old folder.

## Two copies on one Mac

Each copy of the folder has its own database. **The secrets folder
(`~/.granary/secrets/`) and the daily job are shared.** So both copies use the same
bank connections and the same daily number of requests, and connecting or disconnecting in one
does it for both. Installing the daily job from one copy takes it away from the other. Use only
one of them with real accounts.

## Let Claude suggest categories (optional)

[mcp_server/SETUP.md](../mcp_server/SETUP.md) shows how to add the app to the Claude app, and
what Claude then sees.

## When something does not work

**"... can be read by other users. Run: chmod ..."** The app refuses a key that others on this
Mac could read. If somebody else uses this Mac, treat it as leaked: make it useless at the
service and connect again. Otherwise close the folder and its files to everybody but you:

    chmod 700 ~/.granary/secrets
    chmod 600 ~/.granary/secrets/*

**"python3.14: command not found."** Python 3.14 is not installed, or Terminal was open while
you installed it. Open a new window.

**"No module named ..."** You are in another folder, or the packages are missing. Do `cd` and
the last line of step 1 again.

**The database was made by an older version.** This version opens only databases from its own
starting point on. Nothing was changed. Use the version that made it.

**A sync says that it is waiting for matching rows.** Load a newer file from the bank for the
same account, then sync again.
