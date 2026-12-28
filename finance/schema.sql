-- The whole layout of the app's database: every table, index and trigger.
--
-- `db.open_or_create` runs this file ONCE, on a new and empty file. A database that
-- exists is never touched by it. `finance/migrations.py` explains how a later change of
-- the layout reaches databases that are already in use. The views that every figure
-- reads are in `views.sql`, because they are made anew at each start.
--
-- The file is one database transaction (BEGIN at the top, COMMIT at the end), so a new
-- database gets all of it or nothing. The last line writes down the layout's number.
--
-- Words you need to read it:
--
--   * A TABLE holds rows. STRICT makes SQLite refuse a value of the wrong type, such as
--     12.37 in a whole-number column, instead of quietly storing it.
--   * A PRIMARY KEY is the column, or the columns together, that names one row.
--   * REFERENCES is a *foreign key*: the value must be the key of a row in another
--     table. SQLite refuses a value that points at nothing. ON DELETE CASCADE deletes
--     the row together with the one it points at; ON UPDATE CASCADE follows a new name.
--   * A CHECK is a rule for every row. CONSTRAINT gives it a name, which then stands in
--     the error message. An empty value (NULL) passes every CHECK that does not ask.
--   * An INDEX finds rows quickly. A UNIQUE one also refuses a second row with the same
--     values. A *partial* index only looks at the rows its WHERE picks. SQLite treats
--     two empty values as different, so `ifnull(x, 0)` stands where they must be equal.
--   * A TRIGGER is a rule the database runs by itself when a row is added, changed or
--     deleted. RAISE(ABORT, 'text') stops that change and undoes it. The Python code
--     checks first and gives friendlier messages; the triggers are the guarantee,
--     whoever writes to the database.
--
-- Money is always a whole number of cents plus a currency code of three letters. Dates
-- are text such as 2026-01-31; `date(x) IS x` is only true for a real calendar day that
-- is written exactly like that.
--
-- The order matters in one place: SQLite runs the newest trigger of a table first. So
-- the triggers of one table stand here in the order they were invented.

BEGIN;


-- PEOPLE ----------------------------------------------------------------------------

-- The people of the household. The id never changes and means nothing; the name is what
-- the screen shows. `color_family` is a key of the color families in `app/theme.py`.
CREATE TABLE people (
    person_id    TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    color_family TEXT NOT NULL,
    position     INTEGER NOT NULL UNIQUE,
    CONSTRAINT person_id_is_plain
        CHECK (length(person_id) > 0 AND instr(person_id, '+') = 0),
    CONSTRAINT person_name_not_empty CHECK (length(trim(name)) > 0),
    CONSTRAINT person_color_not_empty CHECK (length(color_family) > 0),
    CONSTRAINT person_position_from_one CHECK (position >= 1)
) STRICT;

CREATE UNIQUE INDEX people_one_per_name ON people (lower(name));

-- One or more people together: who owns an account, who paid, who flew. The id is the
-- members' ids joined with '+', so the same people never have two sets. Nothing takes
-- that id apart: the members stand in the next table.
CREATE TABLE person_sets (
    set_id TEXT PRIMARY KEY
) STRICT;

CREATE TABLE person_set_members (
    set_id    TEXT NOT NULL REFERENCES person_sets (set_id),
    person_id TEXT NOT NULL REFERENCES people (person_id),
    PRIMARY KEY (set_id, person_id)
) STRICT, WITHOUT ROWID;

-- Everybody has a set of their own from the start.
CREATE TRIGGER person_gets_own_set
AFTER INSERT ON people
BEGIN
    INSERT INTO person_sets (set_id) VALUES (NEW.person_id);
    INSERT INTO person_set_members (set_id, person_id)
    VALUES (NEW.person_id, NEW.person_id);
END;

CREATE TRIGGER person_id_never_changes
BEFORE UPDATE OF person_id ON people
WHEN NEW.person_id IS NOT OLD.person_id
BEGIN
    SELECT RAISE(ABORT, 'The id of a person never changes.');
END;

-- Every set that something points to.
CREATE VIEW person_sets_in_use AS
SELECT owner AS set_id FROM accounts
UNION
SELECT paid_by FROM overrides WHERE paid_by IS NOT NULL
UNION
SELECT funded_by FROM overrides WHERE funded_by IS NOT NULL
UNION
SELECT for_people FROM overrides WHERE for_people IS NOT NULL
UNION
SELECT gift_for FROM overrides WHERE gift_for IS NOT NULL
UNION
SELECT for_people FROM transaction_splits WHERE for_people IS NOT NULL
UNION
SELECT set_id FROM everybody_since
UNION
SELECT gift_for FROM brokerage_marks WHERE gift_for IS NOT NULL
UNION
SELECT for_people FROM outside_estimates
UNION
SELECT person FROM stays
UNION
SELECT travelers FROM flights;

-- Changing who is in a set that rows point to would change what those rows mean.
CREATE TRIGGER set_members_never_change_by_adding
BEFORE INSERT ON person_set_members
WHEN NEW.set_id IN (SELECT set_id FROM person_sets_in_use)
BEGIN
    SELECT RAISE(ABORT, 'The people of a set in use never change.');
END;

CREATE TRIGGER set_members_never_change_by_editing
BEFORE UPDATE ON person_set_members
WHEN OLD.set_id IN (SELECT set_id FROM person_sets_in_use)
  OR NEW.set_id IN (SELECT set_id FROM person_sets_in_use)
BEGIN
    SELECT RAISE(ABORT, 'The people of a set in use never change.');
END;

CREATE TRIGGER set_members_never_change_by_removing
BEFORE DELETE ON person_set_members
WHEN OLD.set_id IN (SELECT set_id FROM person_sets_in_use)
BEGIN
    SELECT RAISE(ABORT, 'The people of a set in use never change.');
END;


-- ACCOUNTS AND FILES ----------------------------------------------------------------

-- One bank account, card or brokerage account, and the people who own it.
--   export_format  which bank's file layout its files have. Empty means that it takes no
--                  files. Python checks the names, so a new format needs no change here.
--   account_type   empty only for a brokerage account, whose rows are not spending or
--                  income. Python checks that.
--   is_long_term   1 for long-term savings, such as a retirement account.
CREATE TABLE accounts (
    account_id    INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    bank          TEXT NOT NULL,
    owner         TEXT NOT NULL REFERENCES person_sets (set_id),
    currency      TEXT NOT NULL,
    export_format TEXT,
    account_type  TEXT
    CONSTRAINT account_type_is_known
    CHECK (account_type IS NULL
        OR account_type IN ('credit_card', 'checking', 'savings')),
    is_long_term  INTEGER NOT NULL DEFAULT 0
    CONSTRAINT is_long_term_is_yes_or_no CHECK (is_long_term IN (0, 1)),
    CONSTRAINT name_is_not_empty CHECK (length(name) > 0),
    CONSTRAINT currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]')
) STRICT;

-- One batch of rows that arrived together: a file, or what one bank sync brought.
--   pending_skipped      rows the bank had not booked yet. They are left out, because
--                        their amount or text can still change.
--   method               how the batch arrived. `finance/sync_rows.py` has the same
--                        words, and a test compares the two lists.
--   possible_duplicates  rows left out because they look like one that was there.
--   runs_through         the last day a brokerage file covers. Its last row is not that
--                        day: a quiet account has no rows for months, and the file still
--                        knows that nothing happened. The day of loading is never
--                        covered, because it may not be over yet.
CREATE TABLE uploads (
    upload_id           INTEGER PRIMARY KEY,
    account_id          INTEGER NOT NULL REFERENCES accounts (account_id),
    uploaded_at         TEXT NOT NULL,
    file_name           TEXT NOT NULL,
    first_date          TEXT,
    last_date           TEXT,
    rows_added          INTEGER NOT NULL,
    duplicates_skipped  INTEGER NOT NULL,
    pending_skipped     INTEGER NOT NULL DEFAULT 0,
    method              TEXT NOT NULL DEFAULT 'csv',
    possible_duplicates INTEGER NOT NULL DEFAULT 0,
    runs_through        TEXT,
    CONSTRAINT upload_method_is_known
        CHECK (method IN ('csv', 'simplefin', 'enable_banking', 'schwab_api')),
    CONSTRAINT possible_duplicates_not_negative CHECK (possible_duplicates >= 0),
    CONSTRAINT runs_through_is_a_day_of_a_file CHECK (
        runs_through IS NULL
        OR (
            date(runs_through) IS runs_through
            AND method = 'csv'
            AND runs_through < date(uploaded_at)
        )
    ),
    CONSTRAINT first_date_is_iso
        CHECK (first_date IS NULL OR date(first_date) IS first_date),
    CONSTRAINT last_date_is_iso
        CHECK (last_date IS NULL OR date(last_date) IS last_date),
    CONSTRAINT last_date_not_before_first
        CHECK (first_date IS NULL OR last_date IS NULL OR last_date >= first_date),
    CONSTRAINT rows_added_not_negative CHECK (rows_added >= 0),
    CONSTRAINT duplicates_skipped_not_negative CHECK (duplicates_skipped >= 0),
    CONSTRAINT pending_skipped_not_negative CHECK (pending_skipped >= 0)
) STRICT;


-- TRANSACTIONS AND WHAT PEOPLE CORRECT ----------------------------------------------

-- One row exactly as the bank reported it, or one typed in by hand ('manual'). A bank
-- row is never changed; corrections go into `overrides`.
--
-- `fingerprint` and `occurrence` say which bank row this is, so that a file loaded twice
-- adds nothing. The fingerprint is a short code worked out from date, amount and text.
-- `occurrence` counts equal rows within one file: two coffees for the same price on one
-- day are number 1 and 2, and both are kept. A row typed by hand has neither.
-- `bank_category` is the bank's own word for the row, if its file has one.
CREATE TABLE transactions (
    transaction_id INTEGER PRIMARY KEY,
    account_id     INTEGER NOT NULL REFERENCES accounts (account_id),
    upload_id      INTEGER REFERENCES uploads (upload_id),
    txn_date       TEXT NOT NULL,
    amount_cents   INTEGER NOT NULL,
    currency       TEXT NOT NULL,
    description    TEXT NOT NULL,
    source         TEXT NOT NULL,
    fingerprint    TEXT,
    occurrence     INTEGER,
    bank_category  TEXT,
    CONSTRAINT bank_category_is_clean
        CHECK (bank_category IS NULL
               OR (bank_category <> '' AND bank_category = trim(bank_category))),
    CONSTRAINT txn_date_is_iso CHECK (date(txn_date) IS txn_date),
    CONSTRAINT currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]'),
    CONSTRAINT source_is_known CHECK (source IN ('bank', 'manual')),
    CONSTRAINT manual_rows_have_no_upload
        CHECK (source <> 'manual' OR upload_id IS NULL),
    CONSTRAINT occurrence_is_positive CHECK (occurrence IS NULL OR occurrence >= 1),
    CONSTRAINT bank_rows_have_identity CHECK (
        (source = 'bank' AND fingerprint IS NOT NULL AND occurrence IS NOT NULL)
        OR (source = 'manual' AND fingerprint IS NULL AND occurrence IS NULL)
    )
) STRICT;

CREATE INDEX transactions_by_account_and_date
    ON transactions (account_id, txn_date);

-- The last line of defence against loading a bank row twice into one account. The same
-- row in another account is allowed: that is another account's history.
CREATE UNIQUE INDEX transactions_dedup_identity
    ON transactions (account_id, fingerprint, occurrence);

-- Raw bank data is never changed, whoever asks.
CREATE TRIGGER transactions_are_read_only
BEFORE UPDATE ON transactions
WHEN OLD.source = 'bank'
BEGIN
    SELECT RAISE(ABORT, 'Bank rows are read-only; put corrections in overrides.');
END;

-- A row typed by hand may have its date, amount and text corrected, as long as
-- everything else stays true: it is never zero, keeps its amount while it is broken up
-- (the pieces must add up to it), keeps date and amount while it is half of a transfer,
-- and does not change between money in and money out while it belongs to an item.
CREATE TRIGGER manual_row_edits_are_limited
BEFORE UPDATE ON transactions
WHEN OLD.source = 'manual'
BEGIN
    SELECT RAISE(ABORT, 'Only the date, amount, and description of a manual row can change')
    WHERE NEW.transaction_id IS NOT OLD.transaction_id
       OR NEW.account_id IS NOT OLD.account_id
       OR NEW.upload_id IS NOT OLD.upload_id
       OR NEW.currency IS NOT OLD.currency
       OR NEW.source IS NOT OLD.source
       OR NEW.fingerprint IS NOT OLD.fingerprint
       OR NEW.occurrence IS NOT OLD.occurrence;

    SELECT RAISE(ABORT, 'A manual row cannot be 0.00')
    WHERE NEW.amount_cents = 0;

    SELECT RAISE(ABORT, 'A broken-up row keeps its amount; undo the break up first')
    WHERE NEW.amount_cents <> OLD.amount_cents
      AND EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE parent_transaction_id = OLD.transaction_id
      );

    SELECT RAISE(ABORT, 'A row in a transfer keeps its date and amount')
    WHERE (NEW.amount_cents <> OLD.amount_cents OR NEW.txn_date <> OLD.txn_date)
      AND EXISTS (
          SELECT 1 FROM transfer_pairs
          WHERE status = 'confirmed'
            AND (out_transaction_id = OLD.transaction_id
                 OR in_transaction_id = OLD.transaction_id)
      );

    SELECT RAISE(ABORT, 'A linked row cannot change between money in and money out')
    WHERE (NEW.amount_cents > 0) <> (OLD.amount_cents > 0)
      AND EXISTS (
          SELECT 1 FROM item_links WHERE transaction_id = OLD.transaction_id
      );
END;

-- What people corrected on one transaction. An empty column means "no correction".
--   for_whom        not used any more; `for_people` took its place.
--   paid_by         who paid, if not the owner of the account.
--   money_in_kind   whether money in is a refund or income.
--   funded_by       whose spending it counts as, if not the payer's.
--   place_id        where it was, if not where the person was that day.
--   omit_from_map   1 leaves the row out of the Map.
--   extras_by_hand  1 means that the list in `extra_categories` was set by hand, even
--                   when it is empty. Without this mark, "never touched" (follow the
--                   rule) and "emptied on purpose" would look the same.
--   for_people      whom the cost is for. Empty means everybody.
--   gift_for        this income was a gift, for these people.
CREATE TABLE overrides (
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions (transaction_id),
    category       TEXT,
    notes          TEXT,
    for_whom       TEXT,
    paid_by        TEXT REFERENCES person_sets (set_id),
    money_in_kind  TEXT,
    funded_by      TEXT REFERENCES person_sets (set_id),
    place_id       INTEGER REFERENCES places (place_id),
    omit_from_map  INTEGER,
    extras_by_hand INTEGER NOT NULL DEFAULT 0,
    for_people     TEXT REFERENCES person_sets (set_id),
    gift_for       TEXT REFERENCES person_sets (set_id),
    CONSTRAINT override_money_in_kind_is_known
        CHECK (money_in_kind IS NULL OR money_in_kind IN ('refund', 'income')),
    CONSTRAINT override_omit_is_a_flag CHECK (omit_from_map IN (0, 1)),
    CONSTRAINT override_extras_is_a_flag CHECK (extras_by_hand IN (0, 1)),
    CONSTRAINT override_category_not_empty
        CHECK (category IS NULL OR length(category) > 0),
    CONSTRAINT override_for_whom_is_known
        CHECK (for_whom IS NULL OR for_whom IN ('shared', 'personal'))
) STRICT;


-- BROKEN-UP RECEIPTS ----------------------------------------------------------------

-- The pieces of a transaction that was broken up. A piece has no date, account or
-- currency of its own; it uses its parent's, so they can never disagree. Pieces point
-- only at transactions, never at other pieces, so a piece cannot be broken up again.
-- The columns after `amount_cents` mean the same as in `overrides`. An empty
-- `omit_from_map` or `for_people` means "the same as the receipt".
CREATE TABLE transaction_splits (
    split_id              INTEGER PRIMARY KEY,
    parent_transaction_id INTEGER NOT NULL
        REFERENCES transactions (transaction_id),
    piece_number          INTEGER NOT NULL,
    amount_cents          INTEGER NOT NULL,
    category              TEXT,
    notes                 TEXT,
    for_whom              TEXT,
    place_id              INTEGER REFERENCES places (place_id),
    omit_from_map         INTEGER,
    extras_by_hand        INTEGER NOT NULL DEFAULT 0,
    for_people            TEXT REFERENCES person_sets (set_id),
    CONSTRAINT piece_omit_is_a_flag CHECK (omit_from_map IN (0, 1)),
    CONSTRAINT piece_extras_is_a_flag CHECK (extras_by_hand IN (0, 1)),
    CONSTRAINT piece_number_starts_at_one CHECK (piece_number >= 1),
    CONSTRAINT piece_amount_not_zero CHECK (amount_cents <> 0),
    CONSTRAINT piece_category_not_empty
        CHECK (category IS NULL OR length(category) > 0),
    CONSTRAINT piece_for_whom_is_known
        CHECK (for_whom IS NULL OR for_whom IN ('shared', 'personal'))
) STRICT;

CREATE UNIQUE INDEX split_pieces_by_parent_and_number
    ON transaction_splits (parent_transaction_id, piece_number);

-- An expense is broken up into expenses, and a row of zero cannot be broken up. A CHECK
-- only sees one row, so looking up the parent needs a trigger.
CREATE TRIGGER split_piece_sign_matches_parent
BEFORE INSERT ON transaction_splits
BEGIN
    SELECT RAISE(ABORT, 'split piece must have the same sign as its transaction')
    WHERE (
        SELECT amount_cents FROM transactions
        WHERE transaction_id = NEW.parent_transaction_id
    ) = 0
    OR (NEW.amount_cents > 0) <> (
        SELECT amount_cents > 0 FROM transactions
        WHERE transaction_id = NEW.parent_transaction_id
    );
END;

-- Other amounts mean saving a whole new split, which goes through the check that the
-- pieces add up exactly.
CREATE TRIGGER split_piece_amount_is_fixed
BEFORE UPDATE OF amount_cents, parent_transaction_id ON transaction_splits
BEGIN
    SELECT RAISE(ABORT, 'split pieces cannot be changed; save a new split instead');
END;

-- The history of broken-up receipts. Each time a split is saved, one VERSION is written
-- with its pieces. Replacing or undoing a split only marks the old version as ended.
-- `saved_at` is empty where nobody recorded the time: an honest "not recorded" is better
-- than a made-up one. `end_kind` is empty while the version is the current one.
CREATE TABLE split_versions (
    version_id     INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions (transaction_id),
    version_number INTEGER NOT NULL,
    saved_at       TEXT,
    end_kind       TEXT,
    ended_at       TEXT,
    CONSTRAINT version_number_starts_at_one CHECK (version_number >= 1),
    CONSTRAINT version_end_kind_is_known
        CHECK (end_kind IS NULL OR end_kind IN ('replaced', 'undone')),
    CONSTRAINT version_end_has_both_parts
        CHECK ((end_kind IS NULL) = (ended_at IS NULL))
) STRICT;

CREATE UNIQUE INDEX split_versions_one_per_number
    ON split_versions (transaction_id, version_number);

CREATE UNIQUE INDEX split_versions_one_current
    ON split_versions (transaction_id) WHERE end_kind IS NULL;

-- The pieces of one version, as they were saved.
CREATE TABLE split_version_pieces (
    version_id   INTEGER NOT NULL REFERENCES split_versions (version_id),
    piece_number INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    category     TEXT,
    notes        TEXT,
    for_whom     TEXT,
    PRIMARY KEY (version_id, piece_number),
    CONSTRAINT version_piece_amount_not_zero CHECK (amount_cents <> 0),
    CONSTRAINT version_piece_for_whom_is_known
        CHECK (for_whom IS NULL OR for_whom IN ('shared', 'personal'))
) STRICT;

-- The items a version's pieces were linked to, at two moments: when it was 'saved' and
-- when it 'ended'. The item's NAME is copied, because an item can be renamed, joined
-- with another or deleted later, and the history must still say what it was. That is
-- also why `item_id` is no foreign key here.
CREATE TABLE split_version_links (
    version_id   INTEGER NOT NULL REFERENCES split_versions (version_id),
    piece_number INTEGER NOT NULL,
    moment       TEXT NOT NULL,
    item_id      INTEGER NOT NULL,
    item_name    TEXT NOT NULL,
    role         TEXT NOT NULL,
    PRIMARY KEY (version_id, piece_number, moment),
    CONSTRAINT version_link_moment_is_known CHECK (moment IN ('saved', 'ended')),
    CONSTRAINT version_link_role_is_known
        CHECK (role IN ('purchase', 'cost', 'fee', 'sale'))
) STRICT;

-- A version can be marked as ended, once. Nothing else about the history changes.
CREATE TRIGGER split_versions_end_once
BEFORE UPDATE ON split_versions
BEGIN
    SELECT RAISE(ABORT, 'A split version can only be marked as ended, once')
    WHERE NOT (
        OLD.end_kind IS NULL
        AND NEW.end_kind IS NOT NULL
        AND NEW.version_id = OLD.version_id
        AND NEW.transaction_id = OLD.transaction_id
        AND NEW.version_number = OLD.version_number
        AND NEW.saved_at IS OLD.saved_at
    );
END;

CREATE TRIGGER split_versions_are_kept
BEFORE DELETE ON split_versions
BEGIN
    SELECT RAISE(ABORT, 'Split history is never deleted');
END;

CREATE TRIGGER split_version_pieces_are_kept
BEFORE DELETE ON split_version_pieces
BEGIN
    SELECT RAISE(ABORT, 'Split history is never deleted');
END;

CREATE TRIGGER split_version_pieces_are_fixed
BEFORE UPDATE ON split_version_pieces
BEGIN
    SELECT RAISE(ABORT, 'Split history is never changed');
END;

CREATE TRIGGER split_version_links_are_kept
BEFORE DELETE ON split_version_links
BEGIN
    SELECT RAISE(ABORT, 'Split history is never deleted');
END;

CREATE TRIGGER split_version_links_are_fixed
BEFORE UPDATE ON split_version_links
BEGIN
    SELECT RAISE(ABORT, 'Split history is never changed');
END;


-- BROKERAGE HISTORY -----------------------------------------------------------------

-- One row of a brokerage account's history (a purchase, a sale, a dividend), exactly as
-- the bank reported it. It is kept apart from `transactions` on purpose: buying shares
-- can then never show up as spending or income.
--
-- Share counts and prices are whole numbers of ten-thousandths (10.5 shares are 105000),
-- which stay exact when they are added up. An empty `amount_cents` means "no cash moved",
-- which is not the same as 0. `symbol` may be the empty text ''. `fingerprint` and
-- `occurrence` work as in `transactions`.
CREATE TABLE investment_activity (
    activity_id              INTEGER PRIMARY KEY,
    account_id               INTEGER NOT NULL REFERENCES accounts (account_id),
    upload_id                INTEGER NOT NULL REFERENCES uploads (upload_id),
    activity_date            TEXT NOT NULL,
    as_of_date               TEXT,
    action                   TEXT NOT NULL,
    symbol                   TEXT NOT NULL,
    description              TEXT NOT NULL,
    quantity_ten_thousandths INTEGER,
    price_ten_thousandths    INTEGER,
    fees_cents               INTEGER,
    amount_cents             INTEGER,
    currency                 TEXT NOT NULL,
    fingerprint              TEXT NOT NULL,
    occurrence               INTEGER NOT NULL,
    CONSTRAINT activity_date_is_iso CHECK (date(activity_date) IS activity_date),
    CONSTRAINT as_of_date_is_iso
        CHECK (as_of_date IS NULL OR date(as_of_date) IS as_of_date),
    CONSTRAINT currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]'),
    CONSTRAINT fingerprint_is_not_empty CHECK (length(fingerprint) > 0),
    CONSTRAINT occurrence_is_positive CHECK (occurrence >= 1)
) STRICT;

CREATE UNIQUE INDEX investment_activity_dedup_identity
    ON investment_activity (account_id, fingerprint, occurrence);

CREATE INDEX investment_activity_by_account_and_date
    ON investment_activity (account_id, activity_date);

CREATE TRIGGER investment_activity_is_read_only
BEFORE UPDATE ON investment_activity
BEGIN
    SELECT RAISE(ABORT, 'investment activity is read-only');
END;

-- The price of one holding on one day, fetched when somebody asks for it. It is a whole
-- number of ten-thousandths, like the prices above.
CREATE TABLE security_prices (
    symbol                TEXT NOT NULL,
    price_date            TEXT NOT NULL,
    price_ten_thousandths INTEGER NOT NULL,
    currency              TEXT NOT NULL,
    source                TEXT NOT NULL,
    fetched_at            TEXT NOT NULL,
    PRIMARY KEY (symbol, price_date),
    CONSTRAINT price_date_is_iso CHECK (date(price_date) IS price_date),
    CONSTRAINT price_is_positive CHECK (price_ten_thousandths > 0),
    CONSTRAINT price_currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]')
) STRICT;


-- TRANSFERS -------------------------------------------------------------------------

-- Two rows that are one transfer between the household's own accounts. Each side names
-- EITHER a bank row OR a brokerage row:
--   out_transaction_id / out_activity_id   the half where money left
--   in_transaction_id  / in_activity_id    the half where it arrived
-- `status` is 'confirmed', or 'rejected' when the user said that it is no transfer. A
-- rejected pair stays, so that it is never proposed again.
CREATE TABLE transfer_pairs (
    pair_id             INTEGER PRIMARY KEY,
    out_transaction_id  INTEGER REFERENCES transactions (transaction_id),
    out_activity_id     INTEGER REFERENCES investment_activity (activity_id),
    in_transaction_id   INTEGER REFERENCES transactions (transaction_id),
    in_activity_id      INTEGER REFERENCES investment_activity (activity_id),
    status              TEXT NOT NULL,
    made_by             TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    CONSTRAINT pair_status_is_known CHECK (status IN ('confirmed', 'rejected')),
    CONSTRAINT pair_made_by_is_known CHECK (made_by IN ('detected', 'user')),
    -- Each side is exactly one row: a bank row or a brokerage row, never both
    -- and never neither. (`x IS NULL` is 1 or 0, so `<>` says "exactly one".)
    CONSTRAINT pair_out_side_is_one_row
        CHECK ((out_transaction_id IS NULL) <> (out_activity_id IS NULL)),
    CONSTRAINT pair_in_side_is_one_row
        CHECK ((in_transaction_id IS NULL) <> (in_activity_id IS NULL)),
    -- Two brokerage rows are never a pair: at least one half is a bank row.
    CONSTRAINT pair_has_a_bank_half
        CHECK (out_activity_id IS NULL OR in_activity_id IS NULL),
    CONSTRAINT pair_rows_differ
        CHECK (out_transaction_id IS NULL
               OR in_transaction_id IS NULL
               OR out_transaction_id <> in_transaction_id)
) STRICT;

-- One record for each pair, ever.
CREATE UNIQUE INDEX transfer_pairs_one_per_pair
    ON transfer_pairs (
        ifnull(out_transaction_id, 0),
        ifnull(in_transaction_id, 0),
        ifnull(out_activity_id, 0),
        ifnull(in_activity_id, 0)
    );

-- A row is half of one CONFIRMED pair at most; any number of rejected ones may name it.
CREATE UNIQUE INDEX transfer_pairs_one_confirmed_per_out_row
    ON transfer_pairs (out_transaction_id) WHERE status = 'confirmed';

CREATE UNIQUE INDEX transfer_pairs_one_confirmed_per_in_row
    ON transfer_pairs (in_transaction_id) WHERE status = 'confirmed';

CREATE UNIQUE INDEX transfer_pairs_one_confirmed_per_out_activity
    ON transfer_pairs (out_activity_id) WHERE status = 'confirmed';

CREATE UNIQUE INDEX transfer_pairs_one_confirmed_per_in_activity
    ON transfer_pairs (in_activity_id) WHERE status = 'confirmed';

-- The only change a pair may have. The ids are compared with IS, because an empty value
-- is never equal (=) to another one.
CREATE TRIGGER transfer_pair_only_rejects
BEFORE UPDATE ON transfer_pairs
BEGIN
    SELECT RAISE(ABORT, 'A transfer pair can only change from confirmed to rejected')
    WHERE NOT (
        OLD.status = 'confirmed'
        AND NEW.status = 'rejected'
        AND NEW.pair_id = OLD.pair_id
        AND NEW.out_transaction_id IS OLD.out_transaction_id
        AND NEW.in_transaction_id IS OLD.in_transaction_id
        AND NEW.out_activity_id IS OLD.out_activity_id
        AND NEW.in_activity_id IS OLD.in_activity_id
        AND NEW.made_by = OLD.made_by
        AND NEW.created_at = OLD.created_at
    );
END;

-- One half is money out and the other money in, in two accounts. In one currency the
-- amounts must be exactly opposite. In two currencies they differ by nature; Python
-- checks how close they are, because the database cannot convert. Python also checks how
-- many days lie between them.
CREATE TRIGGER transfer_pair_rows_match
BEFORE INSERT ON transfer_pairs
BEGIN
    SELECT RAISE(ABORT, 'A transfer pair must be money out and money in in two accounts')
    WHERE NOT EXISTS (
        SELECT 1
        FROM (
            SELECT account_id, amount_cents, currency
            FROM transactions WHERE transaction_id = NEW.out_transaction_id
            UNION ALL
            SELECT account_id, amount_cents, currency
            FROM investment_activity WHERE activity_id = NEW.out_activity_id
        ) AS out_row
        JOIN (
            SELECT account_id, amount_cents, currency
            FROM transactions WHERE transaction_id = NEW.in_transaction_id
            UNION ALL
            SELECT account_id, amount_cents, currency
            FROM investment_activity WHERE activity_id = NEW.in_activity_id
        ) AS in_row
        WHERE out_row.amount_cents < 0
          AND in_row.amount_cents > 0
          AND in_row.account_id <> out_row.account_id
          AND (
              in_row.currency <> out_row.currency
              OR in_row.amount_cents = -out_row.amount_cents
          )
    );
END;


-- EXCHANGE RATES --------------------------------------------------------------------

-- How many units of `currency` one euro bought on a day, times 1,000,000: 1.8936 is
-- stored as 1893600. Whole numbers keep every conversion exact. Every rate is against
-- the euro, because that is how the European Central Bank publishes them, so the euro
-- itself is never stored.
CREATE TABLE fx_rates (
    rate_date           TEXT NOT NULL,
    currency            TEXT NOT NULL,
    per_euro_millionths INTEGER NOT NULL,
    source              TEXT NOT NULL,
    fetched_at          TEXT NOT NULL,
    PRIMARY KEY (rate_date, currency),
    CONSTRAINT rate_date_is_iso CHECK (date(rate_date) IS rate_date),
    CONSTRAINT rate_currency_is_three_capitals
        CHECK (currency GLOB '[A-Z][A-Z][A-Z]' AND currency <> 'EUR'),
    CONSTRAINT rate_is_positive CHECK (per_euro_millionths > 0)
) STRICT;

-- An old total can never move because a rate was fetched again.
CREATE TRIGGER fx_rates_are_read_only
BEFORE UPDATE ON fx_rates
BEGIN
    SELECT RAISE(ABORT, 'Exchange rates are never overwritten');
END;


-- ITEMS -----------------------------------------------------------------------------

-- Something bought and perhaps sold again, such as a bicycle. The estimate of what it
-- would bring has both an amount and a currency, or neither.
CREATE TABLE items (
    item_id                   INTEGER PRIMARY KEY,
    name                      TEXT NOT NULL,
    status                    TEXT NOT NULL DEFAULT 'held',
    notes                     TEXT,
    estimated_resale_cents    INTEGER,
    estimated_resale_currency TEXT,
    CONSTRAINT item_name_is_not_empty CHECK (length(name) > 0),
    CONSTRAINT item_status_is_known CHECK (status IN ('held', 'sold')),
    CONSTRAINT item_estimate_has_both_parts CHECK (
        (estimated_resale_cents IS NULL) = (estimated_resale_currency IS NULL)
    ),
    CONSTRAINT item_currency_is_three_capitals CHECK (
        estimated_resale_currency IS NULL
        OR (length(estimated_resale_currency) = 3
            AND estimated_resale_currency GLOB '[A-Z][A-Z][A-Z]')
    )
) STRICT;

-- Which item a transaction, or one piece of it, belongs to, and as what. `split_id` is
-- empty for a whole row.
CREATE TABLE item_links (
    link_id        INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions (transaction_id),
    split_id       INTEGER REFERENCES transaction_splits (split_id),
    item_id        INTEGER NOT NULL REFERENCES items (item_id),
    role           TEXT NOT NULL,
    CONSTRAINT item_link_role_is_known
        CHECK (role IN ('purchase', 'cost', 'fee', 'sale'))
) STRICT;

CREATE INDEX item_links_by_item ON item_links (item_id);

-- A whole row has one link at most, and so has each piece.
CREATE UNIQUE INDEX item_links_one_per_row
    ON item_links (transaction_id) WHERE split_id IS NULL;

CREATE UNIQUE INDEX item_links_one_per_piece
    ON item_links (split_id) WHERE split_id IS NOT NULL;

-- A link is refused when it is on a whole row that has pieces, names a piece of another
-- transaction, calls money out a sale (or money in anything else), or is on half of a
-- confirmed transfer. The amount that counts is the piece's own, if there is one.
CREATE TRIGGER item_link_fits_its_row
BEFORE INSERT ON item_links
BEGIN
    SELECT RAISE(ABORT, 'A split receipt is linked through its pieces, not as a whole')
    WHERE NEW.split_id IS NULL
      AND EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE parent_transaction_id = NEW.transaction_id
      );

    SELECT RAISE(ABORT, 'That piece belongs to a different transaction')
    WHERE NEW.split_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE split_id = NEW.split_id
            AND parent_transaction_id = NEW.transaction_id
      );

    SELECT RAISE(ABORT, 'A sale must be money coming in')
    WHERE NEW.role = 'sale'
      AND COALESCE(
          (SELECT amount_cents FROM transaction_splits
           WHERE split_id = NEW.split_id),
          (SELECT amount_cents FROM transactions
           WHERE transaction_id = NEW.transaction_id)
      ) <= 0;

    SELECT RAISE(ABORT, 'A purchase, cost, or fee must be money going out')
    WHERE NEW.role <> 'sale'
      AND COALESCE(
          (SELECT amount_cents FROM transaction_splits
           WHERE split_id = NEW.split_id),
          (SELECT amount_cents FROM transactions
           WHERE transaction_id = NEW.transaction_id)
      ) > 0;

    SELECT RAISE(ABORT, 'A row in a transfer cannot be linked to an item')
    WHERE EXISTS (
        SELECT 1 FROM transfer_pairs
        WHERE status = 'confirmed'
          AND (out_transaction_id = NEW.transaction_id
               OR in_transaction_id = NEW.transaction_id)
    );
END;

-- The same for a link that is changed. A trigger has one event, so this is a second one.
CREATE TRIGGER item_link_change_fits_its_row
BEFORE UPDATE ON item_links
BEGIN
    SELECT RAISE(ABORT, 'A split receipt is linked through its pieces, not as a whole')
    WHERE NEW.split_id IS NULL
      AND EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE parent_transaction_id = NEW.transaction_id
      );

    SELECT RAISE(ABORT, 'That piece belongs to a different transaction')
    WHERE NEW.split_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE split_id = NEW.split_id
            AND parent_transaction_id = NEW.transaction_id
      );

    SELECT RAISE(ABORT, 'A sale must be money coming in')
    WHERE NEW.role = 'sale'
      AND COALESCE(
          (SELECT amount_cents FROM transaction_splits
           WHERE split_id = NEW.split_id),
          (SELECT amount_cents FROM transactions
           WHERE transaction_id = NEW.transaction_id)
      ) <= 0;

    SELECT RAISE(ABORT, 'A purchase, cost, or fee must be money going out')
    WHERE NEW.role <> 'sale'
      AND COALESCE(
          (SELECT amount_cents FROM transaction_splits
           WHERE split_id = NEW.split_id),
          (SELECT amount_cents FROM transactions
           WHERE transaction_id = NEW.transaction_id)
      ) > 0;

    SELECT RAISE(ABORT, 'A row in a transfer cannot be linked to an item')
    WHERE EXISTS (
        SELECT 1 FROM transfer_pairs
        WHERE status = 'confirmed'
          AND (out_transaction_id = NEW.transaction_id
               OR in_transaction_id = NEW.transaction_id)
    );
END;

-- `finance/splits.py` moves the link onto the new pieces first.
CREATE TRIGGER split_piece_parent_not_linked
BEFORE INSERT ON transaction_splits
BEGIN
    SELECT RAISE(ABORT, 'Move the receipt''s item link onto its pieces first')
    WHERE EXISTS (
        SELECT 1 FROM item_links
        WHERE transaction_id = NEW.parent_transaction_id
          AND split_id IS NULL
    );
END;


-- PLACES AND FLIGHTS ----------------------------------------------------------------

-- A country, or a city that belongs to one (`parent_id`).
CREATE TABLE places (
    place_id  INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    latitude  REAL NOT NULL,
    longitude REAL NOT NULL,
    parent_id INTEGER REFERENCES places (place_id),
    CONSTRAINT place_name_is_clean
        CHECK (name <> '' AND name = trim(name)),
    CONSTRAINT place_latitude_in_range
        CHECK (latitude BETWEEN -90 AND 90),
    CONSTRAINT place_longitude_in_range
        CHECK (longitude BETWEEN -180 AND 180),
    CONSTRAINT place_is_not_its_own_parent
        CHECK (parent_id IS NULL OR parent_id <> place_id)
) STRICT;

CREATE UNIQUE INDEX places_one_per_name ON places (lower(name));

CREATE INDEX places_by_parent ON places (parent_id);

-- Two levels only: a place under another one cannot have places under it.
CREATE TRIGGER place_parent_is_top_level_on_insert
BEFORE INSERT ON places
WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'A place can only sit under a top-level place')
    WHERE EXISTS (
        SELECT 1 FROM places
        WHERE place_id = NEW.parent_id AND parent_id IS NOT NULL
    );
END;

CREATE TRIGGER place_parent_is_top_level_on_update
BEFORE UPDATE OF parent_id ON places
WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'A place can only sit under a top-level place')
    WHERE EXISTS (
        SELECT 1 FROM places
        WHERE place_id = NEW.parent_id AND parent_id IS NOT NULL
    );

    SELECT RAISE(ABORT, 'A place with places under it cannot be given a parent')
    WHERE EXISTS (
        SELECT 1 FROM places WHERE parent_id = NEW.place_id
    );
END;

-- Who was where, and when. An empty `end_date` means that the stay still lasts. Stays
-- may overlap; the app only warns.
CREATE TABLE stays (
    stay_id    INTEGER PRIMARY KEY,
    place_id   INTEGER NOT NULL REFERENCES places (place_id),
    person     TEXT NOT NULL REFERENCES person_sets (set_id),
    start_date TEXT NOT NULL,
    end_date   TEXT,
    CONSTRAINT stay_start_is_a_date
        CHECK (date(start_date) IS start_date),
    CONSTRAINT stay_end_is_a_date
        CHECK (end_date IS NULL OR date(end_date) IS end_date),
    CONSTRAINT stay_ends_after_it_starts
        CHECK (end_date IS NULL OR end_date >= start_date)
) STRICT;

CREATE INDEX stays_by_start ON stays (start_date);

CREATE INDEX stays_by_place ON stays (place_id);

CREATE TABLE airports (
    code      TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    latitude  REAL NOT NULL,
    longitude REAL NOT NULL,
    CONSTRAINT airport_code_is_three_capitals
        CHECK (length(code) = 3 AND code = upper(code)
               AND code NOT GLOB '*[^A-Z]*'),
    CONSTRAINT airport_name_not_empty CHECK (name <> ''),
    CONSTRAINT airport_latitude_in_range
        CHECK (latitude BETWEEN -90 AND 90),
    CONSTRAINT airport_longitude_in_range
        CHECK (longitude BETWEEN -180 AND 180)
) STRICT;

-- What a flight cost is worked out from the transactions linked to it. The typed cost
-- (`manual_cost_...`) only counts for a flight without any.
CREATE TABLE flights (
    flight_id            INTEGER PRIMARY KEY,
    origin_code          TEXT NOT NULL REFERENCES airports (code),
    destination_code     TEXT NOT NULL REFERENCES airports (code),
    kind                 TEXT NOT NULL,
    depart_date          TEXT NOT NULL,
    return_date          TEXT,
    travelers            TEXT NOT NULL REFERENCES person_sets (set_id),
    manual_cost_cents    INTEGER,
    manual_cost_currency TEXT,
    CONSTRAINT flight_ends_differ
        CHECK (origin_code <> destination_code),
    CONSTRAINT flight_kind_is_known
        CHECK (kind IN ('one_way', 'round_trip')),
    CONSTRAINT flight_depart_is_a_date
        CHECK (date(depart_date) IS depart_date),
    CONSTRAINT flight_return_is_a_date
        CHECK (return_date IS NULL OR date(return_date) IS return_date),
    CONSTRAINT flight_return_matches_kind
        CHECK (
            (kind = 'one_way' AND return_date IS NULL)
            OR (kind = 'round_trip' AND return_date IS NOT NULL
                AND return_date >= depart_date)
        ),
    CONSTRAINT flight_cost_is_not_negative
        CHECK (manual_cost_cents IS NULL OR manual_cost_cents >= 0),
    CONSTRAINT flight_cost_and_currency_together
        CHECK (
            (manual_cost_cents IS NULL AND manual_cost_currency IS NULL)
            OR (manual_cost_cents IS NOT NULL
                AND manual_cost_currency IS NOT NULL
                AND length(manual_cost_currency) = 3
                AND manual_cost_currency = upper(manual_cost_currency)
                AND manual_cost_currency NOT GLOB '*[^A-Z]*')
        )
) STRICT;

CREATE INDEX flights_by_depart_date ON flights (depart_date);

-- One transaction, or one piece, that paid for one flight.
CREATE TABLE flight_links (
    flight_link_id INTEGER PRIMARY KEY,
    flight_id      INTEGER NOT NULL REFERENCES flights (flight_id),
    transaction_id INTEGER NOT NULL REFERENCES transactions (transaction_id),
    split_id       INTEGER REFERENCES transaction_splits (split_id)
) STRICT;

CREATE INDEX flight_links_by_flight ON flight_links (flight_id);

CREATE UNIQUE INDEX flight_links_one_per_row
    ON flight_links (transaction_id) WHERE split_id IS NULL;

CREATE UNIQUE INDEX flight_links_one_per_piece
    ON flight_links (split_id) WHERE split_id IS NOT NULL;

-- Refused on a whole row that has pieces, for a piece of another transaction, and on
-- half of a confirmed transfer.
CREATE TRIGGER flight_link_fits_its_row
BEFORE INSERT ON flight_links
BEGIN
    SELECT RAISE(ABORT, 'A split receipt is linked through its pieces, not as a whole')
    WHERE NEW.split_id IS NULL
      AND EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE parent_transaction_id = NEW.transaction_id
      );

    SELECT RAISE(ABORT, 'That piece belongs to a different transaction')
    WHERE NEW.split_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM transaction_splits
          WHERE split_id = NEW.split_id
            AND parent_transaction_id = NEW.transaction_id
      );

    SELECT RAISE(ABORT, 'A row in a transfer cannot be linked to a flight')
    WHERE EXISTS (
        SELECT 1 FROM transfer_pairs
        WHERE status = 'confirmed'
          AND (out_transaction_id = NEW.transaction_id
               OR in_transaction_id = NEW.transaction_id)
    );
END;

CREATE TRIGGER flight_links_cannot_be_updated
BEFORE UPDATE ON flight_links
BEGIN
    SELECT RAISE(ABORT, 'A flight link cannot be changed; remove it and add it again');
END;

-- Money out and money in that the Map leaves out together, such as a deposit that was
-- paid back. Each side is a whole row, or one piece.
CREATE TABLE omit_links (
    omit_link_id       INTEGER PRIMARY KEY,
    out_transaction_id INTEGER NOT NULL REFERENCES transactions (transaction_id),
    out_split_id       INTEGER REFERENCES transaction_splits (split_id),
    in_transaction_id  INTEGER NOT NULL REFERENCES transactions (transaction_id),
    in_split_id        INTEGER REFERENCES transaction_splits (split_id),
    CONSTRAINT omit_link_sides_differ
        CHECK (out_transaction_id <> in_transaction_id)
) STRICT;

-- A row or a piece is in one such link at most.
CREATE UNIQUE INDEX omit_links_one_per_out_row
    ON omit_links (out_transaction_id) WHERE out_split_id IS NULL;

CREATE UNIQUE INDEX omit_links_one_per_out_piece
    ON omit_links (out_split_id) WHERE out_split_id IS NOT NULL;

CREATE UNIQUE INDEX omit_links_one_per_in_row
    ON omit_links (in_transaction_id) WHERE in_split_id IS NULL;

CREATE UNIQUE INDEX omit_links_one_per_in_piece
    ON omit_links (in_split_id) WHERE in_split_id IS NOT NULL;

-- The checks of a flight link for both sides, and each side has its direction.
CREATE TRIGGER omit_link_fits_its_rows
BEFORE INSERT ON omit_links
BEGIN
    SELECT RAISE(ABORT, 'A split receipt is linked through its pieces, not as a whole')
    WHERE (NEW.out_split_id IS NULL
           AND EXISTS (SELECT 1 FROM transaction_splits
                       WHERE parent_transaction_id = NEW.out_transaction_id))
       OR (NEW.in_split_id IS NULL
           AND EXISTS (SELECT 1 FROM transaction_splits
                       WHERE parent_transaction_id = NEW.in_transaction_id));

    SELECT RAISE(ABORT, 'That piece belongs to a different transaction')
    WHERE (NEW.out_split_id IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM transaction_splits
                           WHERE split_id = NEW.out_split_id
                             AND parent_transaction_id = NEW.out_transaction_id))
       OR (NEW.in_split_id IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM transaction_splits
                           WHERE split_id = NEW.in_split_id
                             AND parent_transaction_id = NEW.in_transaction_id));

    SELECT RAISE(ABORT, 'The first row must be money going out')
    WHERE COALESCE(
        (SELECT amount_cents FROM transaction_splits
         WHERE split_id = NEW.out_split_id),
        (SELECT amount_cents FROM transactions
         WHERE transaction_id = NEW.out_transaction_id)
    ) >= 0;

    SELECT RAISE(ABORT, 'The second row must be money coming in')
    WHERE COALESCE(
        (SELECT amount_cents FROM transaction_splits
         WHERE split_id = NEW.in_split_id),
        (SELECT amount_cents FROM transactions
         WHERE transaction_id = NEW.in_transaction_id)
    ) <= 0;

    SELECT RAISE(ABORT, 'A row in a transfer cannot be linked this way')
    WHERE EXISTS (
        SELECT 1 FROM transfer_pairs
        WHERE status = 'confirmed'
          AND (out_transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id)
               OR in_transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id))
    );
END;

CREATE TRIGGER omit_links_cannot_be_updated
BEFORE UPDATE ON omit_links
BEGIN
    SELECT RAISE(ABORT, 'An omit link cannot be changed; remove it and add it again');
END;

-- How the Map treats a whole category. One without a row here counts as 'always'.
CREATE TABLE category_map_settings (
    category TEXT PRIMARY KEY,
    map_mode TEXT NOT NULL,
    CONSTRAINT map_category_not_empty CHECK (category <> ''),
    CONSTRAINT map_mode_is_known
        CHECK (map_mode IN ('always', 'net_only', 'never'))
) STRICT;

-- A receipt can only be broken up when no link stands on it as a whole. A flight link is
-- moved onto the pieces by `finance/splits.py` first.
CREATE TRIGGER split_piece_parent_not_flight_linked
BEFORE INSERT ON transaction_splits
BEGIN
    SELECT RAISE(ABORT, 'Move the receipt''s flight link onto its pieces first')
    WHERE EXISTS (
        SELECT 1 FROM flight_links
        WHERE transaction_id = NEW.parent_transaction_id
          AND split_id IS NULL
    );
END;

CREATE TRIGGER split_piece_parent_not_omit_linked
BEFORE INSERT ON transaction_splits
BEGIN
    SELECT RAISE(ABORT, 'A row in an omit link cannot be broken up')
    WHERE EXISTS (
        SELECT 1 FROM omit_links
        WHERE (out_transaction_id = NEW.parent_transaction_id
               AND out_split_id IS NULL)
           OR (in_transaction_id = NEW.parent_transaction_id
               AND in_split_id IS NULL)
    );
END;

-- The directions of the link would no longer be true.
CREATE TRIGGER manual_row_not_flipped_in_omit_link
BEFORE UPDATE ON transactions
WHEN OLD.source = 'manual'
 AND (NEW.amount_cents > 0) <> (OLD.amount_cents > 0)
BEGIN
    SELECT RAISE(ABORT, 'A row in an omit link cannot change between money in and money out')
    WHERE EXISTS (
        SELECT 1 FROM omit_links
        WHERE out_transaction_id = OLD.transaction_id
           OR in_transaction_id = OLD.transaction_id
    );
END;


-- CATEGORIES AND RULES --------------------------------------------------------------

-- The one list of categories. A group exists only through its categories. 'transfer' and
-- 'uncategorized' are built in, so they cannot be in the list.
CREATE TABLE categories (
    name       TEXT PRIMARY KEY,
    group_name TEXT NOT NULL,
    meaning    TEXT,
    CONSTRAINT category_name_is_clean
        CHECK (name <> '' AND name = trim(name)
               AND lower(name) NOT IN ('transfer', 'uncategorized')),
    CONSTRAINT category_group_is_clean
        CHECK (group_name <> '' AND group_name = trim(group_name)),
    CONSTRAINT category_meaning_is_clean
        CHECK (meaning IS NULL OR (meaning <> '' AND meaning = trim(meaning)))
) STRICT;

-- `Fun` and `fun` cannot both exist.
CREATE UNIQUE INDEX categories_one_per_name ON categories (lower(name));

-- A text to look for in a transaction, and the category it then gets.
--   account_id, place_id, direction  the rule only counts there; empty means everywhere,
--                                    or for money in and money out alike.
--   needs_review                     1 lets the rows it decides wait on Review.
--   note                             why the rule exists.
CREATE TABLE rules (
    rule_id      INTEGER PRIMARY KEY,
    pattern      TEXT NOT NULL,
    category     TEXT NOT NULL,
    account_id   INTEGER REFERENCES accounts (account_id),
    place_id     INTEGER REFERENCES places (place_id),
    needs_review INTEGER NOT NULL DEFAULT 0,
    note         TEXT,
    direction    TEXT,
    CONSTRAINT rule_review_is_yes_or_no CHECK (needs_review IN (0, 1)),
    CONSTRAINT rule_direction_is_known
        CHECK (direction IS NULL OR direction IN ('in', 'out')),
    CONSTRAINT rule_pattern_is_clean
        CHECK (pattern <> '' AND pattern = trim(pattern)),
    CONSTRAINT rule_category_is_clean
        CHECK (category <> '' AND category = trim(category)
               AND category <> 'uncategorized')
) STRICT;

-- The same text at most once for each account, place and direction.
CREATE UNIQUE INDEX rules_one_per_text_scope_and_direction
    ON rules (
        lower(pattern),
        ifnull(account_id, 0),
        ifnull(place_id, 0),
        ifnull(direction, '')
    );

-- Categories a row has besides its own one. Totals only use its own. They come from a
-- list set by hand on a row or a piece (here), or from the rule that matches the row
-- (the next table). A rule's extras are never copied onto a row. A category that is used
-- here cannot be deleted.
CREATE TABLE extra_categories (
    extra_id       INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL
        REFERENCES transactions (transaction_id) ON DELETE CASCADE,
    -- NULL for a whole row.
    split_id       INTEGER
        REFERENCES transaction_splits (split_id) ON DELETE CASCADE,
    category       TEXT NOT NULL
        REFERENCES categories (name) ON UPDATE CASCADE,
    -- The order they were chosen in: 1, 2, 3 ...
    position       INTEGER NOT NULL CHECK (position >= 1)
) STRICT;

-- A category at most once for each row, and once for each piece.
CREATE UNIQUE INDEX extra_categories_once_per_row
    ON extra_categories (transaction_id, category) WHERE split_id IS NULL;

CREATE UNIQUE INDEX extra_categories_once_per_piece
    ON extra_categories (split_id, category) WHERE split_id IS NOT NULL;

CREATE INDEX extra_categories_by_category ON extra_categories (category);

CREATE TABLE rule_extra_categories (
    rule_id  INTEGER NOT NULL REFERENCES rules (rule_id) ON DELETE CASCADE,
    category TEXT NOT NULL REFERENCES categories (name) ON UPDATE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 1),
    PRIMARY KEY (rule_id, category)
) STRICT;

CREATE INDEX rule_extra_categories_by_category ON rule_extra_categories (category);

-- What the app suggests for a row without a category: what it remembers of the shop
-- ('memory'), and what Claude suggested ('claude'). Neither ever counts more than a
-- choice made by hand.
--   note            what the business is, in Claude's words.
--   knows_merchant  1 when Claude says that it knows the business.
--   deciding_clue   what decided.
--   how_decided     how it decided, in its own words. Older suggestions have none.
CREATE TABLE category_suggestions (
    suggestion_id  INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL
        REFERENCES transactions (transaction_id) ON DELETE CASCADE,
    split_id       INTEGER
        REFERENCES transaction_splits (split_id) ON DELETE CASCADE,
    category       TEXT NOT NULL
        REFERENCES categories (name) ON DELETE CASCADE,
    source         TEXT NOT NULL,
    -- Only Claude's suggestions have these five.
    note           TEXT,
    knows_merchant INTEGER,
    deciding_clue  TEXT,
    saved_at       TEXT,
    how_decided    TEXT,
    CONSTRAINT suggestion_how_decided_is_clean CHECK (
        how_decided IS NULL
        OR (source = 'claude'
            AND how_decided <> ''
            AND how_decided = trim(how_decided)
            AND length(how_decided) <= 300)
    ),
    CONSTRAINT suggestion_source_is_known
        CHECK (source IN ('memory', 'claude')),
    CONSTRAINT suggestion_memory_is_plain
        CHECK (source <> 'memory'
               OR (note IS NULL
                   AND knows_merchant IS NULL
                   AND deciding_clue IS NULL
                   AND saved_at IS NULL)),
    CONSTRAINT suggestion_claude_is_complete
        CHECK (source <> 'claude'
               OR (note IS NOT NULL
                   AND knows_merchant IS NOT NULL
                   AND deciding_clue IS NOT NULL
                   AND saved_at IS NOT NULL
                   AND knows_merchant IN (0, 1))),
    CONSTRAINT suggestion_claude_note_is_clean
        CHECK (source <> 'claude'
               OR (note <> '' AND note = trim(note) AND length(note) <= 200)),
    CONSTRAINT suggestion_clue_is_known
        CHECK (source <> 'claude'
               OR deciding_clue IN ('name', 'note', 'place', 'surrounding_rows'))
) STRICT;

-- One remembered category and one suggestion of Claude's at most, for each whole row and
-- each piece. `source = 'memory'` and `source = 'claude'` are written the same way in
-- `views.sql`. Otherwise SQLite could not use these indexes there, and the view would be
-- several times slower.
CREATE UNIQUE INDEX category_suggestions_one_memory_per_row
    ON category_suggestions (transaction_id)
    WHERE split_id IS NULL AND source = 'memory';

CREATE UNIQUE INDEX category_suggestions_one_memory_per_piece
    ON category_suggestions (split_id)
    WHERE split_id IS NOT NULL AND source = 'memory';

CREATE UNIQUE INDEX category_suggestions_one_claude_per_row
    ON category_suggestions (transaction_id)
    WHERE split_id IS NULL AND source = 'claude';

CREATE UNIQUE INDEX category_suggestions_one_claude_per_piece
    ON category_suggestions (split_id)
    WHERE split_id IS NOT NULL AND source = 'claude';

-- The rows that belong to a charge that comes every month. The app finds them again
-- after each upload (`finance/recurring.py`); nobody chooses them by hand.
CREATE TABLE monthly_charges (
    transaction_id     INTEGER PRIMARY KEY
        REFERENCES transactions (transaction_id) ON DELETE CASCADE,
    merchant_key       TEXT NOT NULL CHECK (merchant_key <> ''),
    usual_amount_cents INTEGER NOT NULL CHECK (usual_amount_cents > 0),
    currency           TEXT NOT NULL CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    charge_count       INTEGER NOT NULL CHECK (charge_count >= 3)
) STRICT;

-- How the last run of each automatic job ended, so that the app can say when one has
-- failed or stopped. Never an error's text: that could hold something from a real row.
CREATE TABLE category_job_runs (
    job                 TEXT PRIMARY KEY,
    outcome             TEXT NOT NULL,
    finished_at         TEXT NOT NULL,
    -- How many rows the last GOOD run remembered or found.
    row_count           INTEGER NOT NULL,
    -- The newest upload the last GOOD run had seen (0: none). A newer upload that
    -- added rows means the job has not run since, so it has stopped.
    last_good_upload_id INTEGER NOT NULL,
    CONSTRAINT job_is_known CHECK (job IN ('shop_memory', 'monthly_charges')),
    CONSTRAINT job_outcome_is_known CHECK (outcome IN ('done', 'failed')),
    CONSTRAINT job_counts_are_not_negative
        CHECK (row_count >= 0 AND last_good_upload_id >= 0)
) STRICT;

-- A change without an upload (a cash entry, say) puts the names of the jobs here, and a
-- good run takes its own name away. A name still here means: not run since.
CREATE TABLE category_jobs_due (
    job TEXT PRIMARY KEY,
    CONSTRAINT due_job_is_known CHECK (job IN ('shop_memory', 'monthly_charges'))
) STRICT;

-- Money in with one of these categories is a refund, never income. No rows means that no
-- category does this. It is no foreign key, because a new database has this row before
-- it has any categories.
CREATE TABLE refund_categories (
    name TEXT PRIMARY KEY CHECK (name <> '' AND name = trim(name))
) STRICT;

-- Settings with exactly one value each.
CREATE TABLE app_settings (
    key   TEXT PRIMARY KEY CHECK (key IN ('monthly_default_category')),
    value TEXT NOT NULL CHECK (value <> '' AND value = trim(value))
) STRICT;

-- A new name for a category never changes how its money counts.
CREATE TRIGGER category_settings_follow_a_rename
AFTER UPDATE OF name ON categories
WHEN OLD.name <> NEW.name
BEGIN
    -- Add the new name only if the old one was chosen and the new one is not there
    -- yet, then take the old name off.
    INSERT INTO refund_categories (name)
    SELECT NEW.name
    WHERE OLD.name IN (SELECT name FROM refund_categories)
      AND NEW.name NOT IN (SELECT name FROM refund_categories);
    DELETE FROM refund_categories WHERE name = OLD.name;

    UPDATE app_settings SET value = NEW.name
    WHERE key = 'monthly_default_category' AND value = OLD.name;
END;

-- The number of the color each group keeps. `app/theme.py` says which color that is. A
-- color worked out from the name would change with the name.
CREATE TABLE group_colors (
    group_name   TEXT PRIMARY KEY,
    color_number INTEGER NOT NULL,
    CONSTRAINT colored_group_name_is_clean CHECK (
        group_name <> '' AND group_name = trim(group_name)
    ),
    CONSTRAINT color_number_starts_at_one CHECK (color_number >= 1)
) STRICT;


-- THE SAME ROW FROM TWO SOURCES -----------------------------------------------------

-- A purchase can arrive twice, in a file and by a bank sync, with another text and a day
-- or two apart. A mark says "leave this newer row out; it looks like that older one".
-- The bank's row itself is never changed or deleted, and changing the mark is the undo.
-- `transaction_id` is UNIQUE: after "keep both", a row is never marked again.
CREATE TABLE possible_duplicates (
    mark_id                INTEGER PRIMARY KEY,
    transaction_id         INTEGER NOT NULL UNIQUE
                               REFERENCES transactions (transaction_id),
    matched_transaction_id INTEGER NOT NULL
                               REFERENCES transactions (transaction_id),
    found_at               TEXT NOT NULL,
    status                 TEXT NOT NULL,
    status_changed_at      TEXT NOT NULL,
    CONSTRAINT status_is_known
        CHECK (status IN ('waiting', 'confirmed', 'kept_both')),
    CONSTRAINT rows_are_different
        CHECK (transaction_id <> matched_transaction_id)
) STRICT;

-- A row is the partner of one live mark at most. After "keep both" it is free again.
CREATE UNIQUE INDEX possible_duplicates_one_live_partner
    ON possible_duplicates (matched_transaction_id)
    WHERE status <> 'kept_both';

-- Two bank rows of one account with the same amount, which arrived in different ways. So
-- a mistake in the code can never hide a row that has nothing to do with it. Python
-- checks how many days lie between them.
CREATE TRIGGER possible_duplicate_rows_match
BEFORE INSERT ON possible_duplicates
BEGIN
    SELECT RAISE(ABORT, 'A possible duplicate must be two bank rows of one account with the same amount and currency, from different methods')
    WHERE NOT EXISTS (
        SELECT 1
        FROM transactions AS marked
        JOIN uploads AS marked_upload
            ON marked_upload.upload_id = marked.upload_id
        JOIN transactions AS matched
            ON matched.transaction_id = NEW.matched_transaction_id
        JOIN uploads AS matched_upload
            ON matched_upload.upload_id = matched.upload_id
        WHERE marked.transaction_id = NEW.transaction_id
          AND marked.source = 'bank'
          AND matched.source = 'bank'
          AND marked.account_id = matched.account_id
          AND marked.currency = matched.currency
          AND marked.amount_cents = matched.amount_cents
          AND marked_upload.method <> matched_upload.method
    );
END;


-- REFUNDS ---------------------------------------------------------------------------

-- One refund and the purchase it belongs to. The refund then counts in the month and
-- category of its purchase, so the two cancel out. Only the link is stored; the view
-- looks the purchase up each time. Each side is a whole row, or one piece. There is no
-- ON DELETE: a linked piece cannot be deleted, or the link would vanish unseen.
CREATE TABLE refund_links (
    refund_link_id          INTEGER PRIMARY KEY,
    refund_transaction_id   INTEGER NOT NULL
        REFERENCES transactions (transaction_id),
    refund_split_id         INTEGER REFERENCES transaction_splits (split_id),
    purchase_transaction_id INTEGER NOT NULL
        REFERENCES transactions (transaction_id),
    purchase_split_id       INTEGER REFERENCES transaction_splits (split_id),
    -- 1 when the app broke the refund up to share it over a receipt's pieces.
    -- Unlinking such a refund puts it back together.
    made_by_sharing         INTEGER NOT NULL DEFAULT 0,
    created_at              TEXT NOT NULL,
    CONSTRAINT refund_link_sides_differ
        CHECK (refund_transaction_id <> purchase_transaction_id),
    CONSTRAINT refund_link_sharing_is_a_flag CHECK (made_by_sharing IN (0, 1))
) STRICT;

-- A refund has one purchase at most. A purchase can have many refunds.
CREATE UNIQUE INDEX refund_links_one_per_row
    ON refund_links (refund_transaction_id) WHERE refund_split_id IS NULL;

CREATE UNIQUE INDEX refund_links_one_per_piece
    ON refund_links (refund_split_id) WHERE refund_split_id IS NOT NULL;

CREATE INDEX refund_links_by_purchase ON refund_links (purchase_transaction_id);

CREATE INDEX refund_links_by_purchase_piece ON refund_links (purchase_split_id);

-- The user said that this money in has no purchase, so the app stops suggesting one.
CREATE TABLE refunds_without_purchase (
    transaction_id INTEGER NOT NULL
        REFERENCES transactions (transaction_id) ON DELETE CASCADE,
    -- NULL for a whole row.
    split_id       INTEGER
        REFERENCES transaction_splits (split_id) ON DELETE CASCADE,
    created_at     TEXT NOT NULL
) STRICT;

CREATE UNIQUE INDEX refunds_without_purchase_one_per_row
    ON refunds_without_purchase (transaction_id) WHERE split_id IS NULL;

CREATE UNIQUE INDEX refunds_without_purchase_one_per_piece
    ON refunds_without_purchase (split_id) WHERE split_id IS NOT NULL;

-- What a link must fit, on both sides.
CREATE TRIGGER refund_link_fits_its_rows
BEFORE INSERT ON refund_links
BEGIN
    SELECT RAISE(ABORT, 'A split receipt is linked through its pieces, not as a whole')
    WHERE (NEW.refund_split_id IS NULL
           AND EXISTS (SELECT 1 FROM transaction_splits
                       WHERE parent_transaction_id = NEW.refund_transaction_id))
       OR (NEW.purchase_split_id IS NULL
           AND EXISTS (SELECT 1 FROM transaction_splits
                       WHERE parent_transaction_id = NEW.purchase_transaction_id));

    SELECT RAISE(ABORT, 'That piece belongs to a different transaction')
    WHERE (NEW.refund_split_id IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM transaction_splits
                           WHERE split_id = NEW.refund_split_id
                             AND parent_transaction_id = NEW.refund_transaction_id))
       OR (NEW.purchase_split_id IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM transaction_splits
                           WHERE split_id = NEW.purchase_split_id
                             AND parent_transaction_id = NEW.purchase_transaction_id));

    SELECT RAISE(ABORT, 'A refund must be money coming in')
    WHERE COALESCE(
        (SELECT amount_cents FROM transaction_splits
         WHERE split_id = NEW.refund_split_id),
        (SELECT amount_cents FROM transactions
         WHERE transaction_id = NEW.refund_transaction_id)
    ) <= 0;

    SELECT RAISE(ABORT, 'A purchase must be money going out')
    WHERE COALESCE(
        (SELECT amount_cents FROM transaction_splits
         WHERE split_id = NEW.purchase_split_id),
        (SELECT amount_cents FROM transactions
         WHERE transaction_id = NEW.purchase_transaction_id)
    ) >= 0;

    SELECT RAISE(ABORT, 'A row in a transfer cannot be linked to a refund or purchase')
    WHERE EXISTS (
        SELECT 1 FROM transfer_pairs
        WHERE status = 'confirmed'
          AND (out_transaction_id
                   IN (NEW.refund_transaction_id, NEW.purchase_transaction_id)
               OR in_transaction_id
                   IN (NEW.refund_transaction_id, NEW.purchase_transaction_id))
    );

    SELECT RAISE(ABORT, 'A row hidden as a possible duplicate cannot be linked')
    WHERE EXISTS (
        SELECT 1 FROM possible_duplicates
        WHERE status IN ('waiting', 'confirmed')
          AND transaction_id
              IN (NEW.refund_transaction_id, NEW.purchase_transaction_id)
    );

    -- `IS` also matches NULL with NULL, so this covers whole rows and pieces.
    SELECT RAISE(ABORT, 'A refund that is linked to an item cannot have a purchase')
    WHERE EXISTS (
        SELECT 1 FROM item_links
        WHERE transaction_id = NEW.refund_transaction_id
          AND split_id IS NEW.refund_split_id
    );
END;

CREATE TRIGGER refund_links_cannot_be_updated
BEFORE UPDATE ON refund_links
BEGIN
    SELECT RAISE(ABORT, 'A refund link cannot be changed; remove it and add it again');
END;

-- An earlier "No purchase" is out of date now.
CREATE TRIGGER refund_link_clears_no_purchase
AFTER INSERT ON refund_links
BEGIN
    DELETE FROM refunds_without_purchase
    WHERE transaction_id = NEW.refund_transaction_id
      AND split_id IS NEW.refund_split_id;
END;

CREATE TRIGGER refund_without_purchase_fits_its_row
BEFORE INSERT ON refunds_without_purchase
BEGIN
    SELECT RAISE(ABORT, 'That piece belongs to a different transaction')
    WHERE NEW.split_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM transaction_splits
                      WHERE split_id = NEW.split_id
                        AND parent_transaction_id = NEW.transaction_id);

    SELECT RAISE(ABORT, 'Only money coming in can have no purchase')
    WHERE COALESCE(
        (SELECT amount_cents FROM transaction_splits WHERE split_id = NEW.split_id),
        (SELECT amount_cents FROM transactions
         WHERE transaction_id = NEW.transaction_id)
    ) <= 0;
END;

-- From here on: what a linked row may not become until it is unlinked. It cannot be
-- broken up.
CREATE TRIGGER split_piece_parent_not_refund_linked
BEFORE INSERT ON transaction_splits
BEGIN
    SELECT RAISE(ABORT, 'A row linked to a refund or purchase cannot be broken up')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE (refund_transaction_id = NEW.parent_transaction_id
               AND refund_split_id IS NULL)
           OR (purchase_transaction_id = NEW.parent_transaction_id
               AND purchase_split_id IS NULL)
    );
END;

-- It cannot be half of a transfer.
CREATE TRIGGER transfer_pair_rows_not_refund_linked
BEFORE INSERT ON transfer_pairs
WHEN NEW.status = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, 'A row linked to a refund or purchase cannot be a transfer')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id)
           OR purchase_transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id)
    );
END;

CREATE TRIGGER transfer_pair_change_not_refund_linked
BEFORE UPDATE ON transfer_pairs
WHEN NEW.status = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, 'A row linked to a refund or purchase cannot be a transfer')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id)
           OR purchase_transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id)
    );
END;

-- A linked refund cannot belong to an item, which would make it a sale, and that is
-- income. A purchase still may.
CREATE TRIGGER item_link_not_on_a_linked_refund
BEFORE INSERT ON item_links
BEGIN
    SELECT RAISE(ABORT, 'A refund linked to its purchase cannot be linked to an item')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id = NEW.transaction_id
          AND refund_split_id IS NEW.split_id
    );
END;

CREATE TRIGGER item_link_change_not_on_a_linked_refund
BEFORE UPDATE OF transaction_id, split_id ON item_links
BEGIN
    SELECT RAISE(ABORT, 'A refund linked to its purchase cannot be linked to an item')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id = NEW.transaction_id
          AND refund_split_id IS NEW.split_id
    );
END;

-- It cannot be hidden as a possible duplicate.
CREATE TRIGGER duplicate_mark_not_on_a_refund_link
BEFORE INSERT ON possible_duplicates
WHEN NEW.status IN ('waiting', 'confirmed')
BEGIN
    SELECT RAISE(ABORT, 'A row linked to a refund or purchase cannot be hidden')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id = NEW.transaction_id
           OR purchase_transaction_id = NEW.transaction_id
    );
END;

CREATE TRIGGER duplicate_mark_change_not_on_a_refund_link
BEFORE UPDATE ON possible_duplicates
WHEN NEW.status IN ('waiting', 'confirmed')
BEGIN
    SELECT RAISE(ABORT, 'A row linked to a refund or purchase cannot be hidden')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id = NEW.transaction_id
           OR purchase_transaction_id = NEW.transaction_id
    );
END;

-- One typed by hand cannot change between money in and money out.
CREATE TRIGGER manual_row_not_flipped_in_refund_link
BEFORE UPDATE ON transactions
WHEN OLD.source = 'manual'
 AND (NEW.amount_cents > 0) <> (OLD.amount_cents > 0)
BEGIN
    SELECT RAISE(ABORT, 'A row linked to a refund or purchase cannot change between money in and money out')
    WHERE EXISTS (
        SELECT 1 FROM refund_links
        WHERE refund_transaction_id = OLD.transaction_id
           OR purchase_transaction_id = OLD.transaction_id
    );
END;


-- DELETED TRANSACTIONS --------------------------------------------------------------

-- Deleting never erases a row, because the next file would bring it back as a new one.
-- It gets a mark here, the view leaves it out, and taking the mark away restores it with
-- everything that hangs on it.
--   copy_of  empty when the user deleted this row. Otherwise the row arrived later, looks
--            like that deleted one and was left out too. It points at the ROW, not at
--            its mark, so it can stay left out after that row is restored.
CREATE TABLE deleted_transactions (
    transaction_id INTEGER PRIMARY KEY
        REFERENCES transactions (transaction_id),
    deleted_at     TEXT NOT NULL,
    copy_of        INTEGER REFERENCES transactions (transaction_id),
    CONSTRAINT deleted_at_is_given CHECK (deleted_at <> ''),
    CONSTRAINT deleted_copy_is_another_row
        CHECK (copy_of IS NULL OR copy_of <> transaction_id)
) STRICT;

CREATE INDEX deleted_transactions_by_original
    ON deleted_transactions (copy_of) WHERE copy_of IS NOT NULL;

CREATE TRIGGER deleted_copy_looks_like_its_original
BEFORE INSERT ON deleted_transactions
WHEN NEW.copy_of IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'A copy looks like the deleted row it belongs to.')
    WHERE NOT EXISTS (
        SELECT 1 FROM transactions AS copy
        JOIN transactions AS original ON original.transaction_id = NEW.copy_of
        WHERE copy.transaction_id = NEW.transaction_id
          AND copy.source = 'bank' AND original.source = 'bank'
          AND copy.account_id = original.account_id
          AND copy.currency = original.currency
          AND copy.amount_cents = original.amount_cents
    );
END;

CREATE TRIGGER deleted_mark_never_changes
BEFORE UPDATE ON deleted_transactions
BEGIN
    SELECT RAISE(ABORT, 'A deletion is taken back, never changed.');
END;

-- While a row is deleted, nothing may pair, link, break up or edit it. Otherwise it
-- could not come back as it was. Corrections have no such trigger: a category that is
-- renamed has to reach deleted rows too.
CREATE TRIGGER deleted_row_not_paired
BEFORE INSERT ON transfer_pairs
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions
    WHERE transaction_id IN (NEW.out_transaction_id, NEW.in_transaction_id)
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be paired.');
END;

CREATE TRIGGER deleted_row_keeps_its_pair
BEFORE UPDATE ON transfer_pairs
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions
    WHERE transaction_id IN (OLD.out_transaction_id, OLD.in_transaction_id,
                             NEW.out_transaction_id, NEW.in_transaction_id)
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction keeps its pair.');
END;

CREATE TRIGGER deleted_row_not_refund_linked
BEFORE INSERT ON refund_links
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions
    WHERE transaction_id IN (NEW.refund_transaction_id, NEW.purchase_transaction_id)
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be linked.');
END;

CREATE TRIGGER deleted_row_not_item_linked
BEFORE INSERT ON item_links
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions WHERE transaction_id = NEW.transaction_id
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be linked.');
END;

CREATE TRIGGER deleted_row_not_flight_linked
BEFORE INSERT ON flight_links
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions WHERE transaction_id = NEW.transaction_id
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be linked.');
END;

CREATE TRIGGER deleted_row_not_broken_up
BEFORE INSERT ON transaction_splits
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions
    WHERE transaction_id = NEW.parent_transaction_id
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be broken up.');
END;

CREATE TRIGGER deleted_row_keeps_its_pieces
BEFORE DELETE ON transaction_splits
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions
    WHERE transaction_id = OLD.parent_transaction_id
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction keeps its pieces.');
END;

-- For rows typed by hand; a bank row can never be changed anyway.
CREATE TRIGGER deleted_row_not_edited
BEFORE UPDATE ON transactions
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions WHERE transaction_id = OLD.transaction_id
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be changed.');
END;

CREATE TRIGGER deleted_row_not_a_new_duplicate
BEFORE INSERT ON possible_duplicates
WHEN EXISTS (
    SELECT 1 FROM deleted_transactions
    WHERE transaction_id IN (NEW.transaction_id, NEW.matched_transaction_id)
)
BEGIN
    SELECT RAISE(ABORT, 'A deleted transaction cannot be a possible duplicate.');
END;


-- WHO CARRIED WHAT ------------------------------------------------------------------

-- Who "everybody" is: from this transaction number on, these people. The line with the
-- largest number that is not above a transaction's own number counts for it. So old
-- costs stay with those who were there when somebody joins or moves out. Numbers are
-- used, not dates, because a file can bring old transactions at any time.
CREATE TABLE everybody_since (
    first_transaction_id INTEGER PRIMARY KEY
        CONSTRAINT everybody_starts_at_one_or_later CHECK (first_transaction_id >= 1),
    set_id               TEXT NOT NULL REFERENCES person_sets (set_id)
) STRICT;

-- The day from which Overview adds up who carried what. No row means: not chosen yet.
CREATE TABLE carried_since (
    only_row  INTEGER PRIMARY KEY
        CONSTRAINT carried_since_has_one_row CHECK (only_row = 1),
    first_day TEXT NOT NULL,
    CONSTRAINT first_day_is_iso CHECK (date(first_day) IS first_day)
) STRICT;

-- Spending from an account the app does not know, as one amount for all its days.
-- `last_transaction_id` is the newest transaction at the moment of typing (0 without
-- any). An account whose first transaction has a larger number turned up later.
CREATE TABLE outside_estimates (
    estimate_id         INTEGER PRIMARY KEY,
    person_id           TEXT NOT NULL REFERENCES people (person_id),
    account_name        TEXT NOT NULL,
    first_day           TEXT NOT NULL,
    last_day            TEXT NOT NULL,
    amount_cents        INTEGER NOT NULL,
    currency            TEXT NOT NULL,
    for_people          TEXT NOT NULL REFERENCES person_sets (set_id),
    typed_at            TEXT NOT NULL,
    last_transaction_id INTEGER NOT NULL,
    CONSTRAINT estimate_account_is_named CHECK (trim(account_name) <> ''),
    CONSTRAINT estimate_first_day_is_iso CHECK (date(first_day) IS first_day),
    CONSTRAINT estimate_last_day_is_iso CHECK (date(last_day) IS last_day),
    CONSTRAINT estimate_days_are_in_order CHECK (first_day <= last_day),
    CONSTRAINT estimate_is_above_zero CHECK (amount_cents > 0),
    CONSTRAINT estimate_currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]')
) STRICT;


-- WHAT BROKERAGE MONEY WAS ----------------------------------------------------------

-- Wages can arrive in a brokerage account, and money can leave it for an account nobody
-- can load. The app cannot know what such money was, so a person says it: 'income' with
-- a category, a 'gift' for some people, or 'sent' to one person.
CREATE TABLE brokerage_marks (
    activity_id INTEGER PRIMARY KEY REFERENCES investment_activity (activity_id),
    kind        TEXT NOT NULL,
    category    TEXT REFERENCES categories (name) ON UPDATE CASCADE,
    gift_for    TEXT REFERENCES person_sets (set_id),
    sent_to     TEXT REFERENCES people (person_id),
    marked_at   TEXT NOT NULL,
    CONSTRAINT mark_kind_is_known CHECK (kind IN ('income', 'gift', 'sent')),
    CONSTRAINT category_only_with_income
        CHECK ((category IS NOT NULL) = (kind = 'income')),
    CONSTRAINT people_only_with_gift
        CHECK ((gift_for IS NOT NULL) = (kind = 'gift')),
    CONSTRAINT person_only_with_sent
        CHECK ((sent_to IS NOT NULL) = (kind = 'sent'))
) STRICT;

CREATE TRIGGER mark_fits_the_direction
BEFORE INSERT ON brokerage_marks
BEGIN
    SELECT RAISE(ABORT, 'Income and gifts are money in, and sent money is money out')
    WHERE NOT EXISTS (
        SELECT 1 FROM investment_activity AS activity
        WHERE activity.activity_id = NEW.activity_id
          AND CASE NEW.kind WHEN 'sent' THEN activity.amount_cents < 0
                            ELSE activity.amount_cents > 0 END
    );
END;

-- Half of a transfer counts nowhere, so it can have no mark. The other way round, a
-- marked row can only become half of a transfer after its mark is gone.
CREATE TRIGGER mark_is_no_half_of_a_transfer
BEFORE INSERT ON brokerage_marks
BEGIN
    SELECT RAISE(ABORT, 'Half of a confirmed transfer cannot be marked')
    WHERE EXISTS (
        SELECT 1 FROM transfer_pairs
        WHERE status = 'confirmed'
          AND NEW.activity_id IN (out_activity_id, in_activity_id)
    );
END;

CREATE TRIGGER transfer_pair_has_no_mark
BEFORE INSERT ON transfer_pairs
WHEN NEW.status = 'confirmed'
BEGIN
    SELECT RAISE(ABORT, 'A marked brokerage row cannot be half of a transfer')
    WHERE EXISTS (
        SELECT 1 FROM brokerage_marks
        WHERE activity_id IN (NEW.out_activity_id, NEW.in_activity_id)
    );
END;

-- Another answer is a new mark, so that it passes the checks above. Only the category
-- may change, because categories can be renamed and joined.
CREATE TRIGGER mark_only_changes_its_category
BEFORE UPDATE ON brokerage_marks
BEGIN
    SELECT RAISE(ABORT, 'Only the category of a mark can change')
    WHERE NEW.activity_id <> OLD.activity_id
       OR NEW.kind <> OLD.kind
       OR NEW.gift_for IS NOT OLD.gift_for
       OR NEW.sent_to IS NOT OLD.sent_to
       OR NEW.marked_at <> OLD.marked_at;
END;


-- BANK SYNCING ----------------------------------------------------------------------
--
-- No table here holds a secret. Those live in a folder of their own outside the project
-- (`finance/credentials.py`).

-- Which of the app's accounts is fetched from which bank-data service. `sign_status`
-- says whether the service's plus and minus were shown to match the account's own files.
-- A sync whose signs do not match is refused.
CREATE TABLE account_links (
    link_id            INTEGER PRIMARY KEY,
    account_id         INTEGER NOT NULL UNIQUE REFERENCES accounts (account_id),
    service            TEXT NOT NULL,
    service_account_id TEXT NOT NULL,
    automatic_sync     INTEGER NOT NULL DEFAULT 1,
    linked_at          TEXT NOT NULL,
    sign_status        TEXT NOT NULL DEFAULT 'unchecked',
    sign_checked_at    TEXT,
    CONSTRAINT sign_status_is_known
        CHECK (sign_status IN ('unchecked', 'confirmed', 'refused')),
    CONSTRAINT link_service_is_known
        CHECK (service IN ('simplefin', 'enable_banking', 'schwab_api')),
    CONSTRAINT service_account_id_not_empty
        CHECK (length(trim(service_account_id)) > 0),
    CONSTRAINT automatic_sync_is_yes_or_no CHECK (automatic_sync IN (0, 1)),
    UNIQUE (service, service_account_id)
) STRICT;

-- One row for each sync, whatever started it.
CREATE TABLE sync_runs (
    run_id      INTEGER PRIMARY KEY,
    started_by  TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    CONSTRAINT run_started_by_is_known
        CHECK (started_by IN ('button', 'startup', 'daily')),
    CONSTRAINT run_status_is_known
        CHECK (status IN ('running', 'finished', 'abandoned'))
) STRICT;

-- How one sync went for one account.
--   needs_csv_before  the service could not reach back to the account's last row: what
--                     came before this day needs a file.
--   rows_offered      how many booked rows the service sent. Empty when none were read.
CREATE TABLE sync_run_accounts (
    result_id        INTEGER PRIMARY KEY,
    run_id           INTEGER NOT NULL REFERENCES sync_runs (run_id),
    account_id       INTEGER NOT NULL REFERENCES accounts (account_id),
    service          TEXT NOT NULL,
    outcome          TEXT NOT NULL,
    reason           TEXT,
    upload_id        INTEGER REFERENCES uploads (upload_id),
    try_again_after  TEXT,
    recorded_at      TEXT NOT NULL,
    needs_csv_before TEXT,
    rows_offered     INTEGER CHECK (rows_offered IS NULL OR rows_offered >= 0),
    CONSTRAINT result_service_is_known
        CHECK (service IN ('simplefin', 'enable_banking', 'schwab_api')),
    CONSTRAINT outcome_is_known
        CHECK (outcome IN ('done', 'skipped', 'stopped')),
    -- A finished account has an upload and no reason; any other has a reason and no
    -- upload.
    CONSTRAINT done_has_upload_and_no_reason CHECK (
        (outcome = 'done' AND upload_id IS NOT NULL AND reason IS NULL)
        OR (outcome <> 'done' AND upload_id IS NULL AND reason IS NOT NULL)
    ),
    UNIQUE (run_id, account_id)
) STRICT;

-- One row at most: the sync that is running now. The app and the daily job both read it,
-- so two syncs never run together.
CREATE TABLE sync_lock (
    lock_id    INTEGER PRIMARY KEY CHECK (lock_id = 1),
    run_id     INTEGER NOT NULL REFERENCES sync_runs (run_id),
    started_by TEXT NOT NULL,
    locked_at  TEXT NOT NULL
) STRICT;

-- One row for each request to a service, written BEFORE it is sent. So the count of the
-- last 24 hours, which must stay under the service's limit, can only be too high.
CREATE TABLE sync_requests (
    request_id INTEGER PRIMARY KEY,
    run_id     INTEGER REFERENCES sync_runs (run_id),
    service    TEXT NOT NULL,
    purpose    TEXT NOT NULL DEFAULT 'sync',
    sent_at    TEXT NOT NULL,
    CONSTRAINT request_service_is_known
        CHECK (service IN ('simplefin', 'enable_banking', 'schwab_api')),
    CONSTRAINT request_purpose_is_known
        CHECK (purpose IN ('sync', 'connect', 'account_list', 'month_check',
                           'sample')),
    -- A sync's request belongs to its run; any other request belongs to none.
    CONSTRAINT run_only_for_sync_requests CHECK (
        (purpose = 'sync' AND run_id IS NOT NULL)
        OR (purpose <> 'sync' AND run_id IS NULL)
    )
) STRICT;

CREATE INDEX sync_requests_by_service_time ON sync_requests (service, sent_at);

-- What an account was worth at one sync. A *snapshot* is a picture of one moment: it is
-- added and never changed.
--   run_id         empty only for invented sample data.
--   signs_proven   0 while the check of plus and minus still waits. Anything that shows
--                  such a balance has to mark it.
--   holding_count  how many holdings the same reply listed. 0 means none; empty means
--                  that the reply had no list the app could read.
CREATE TABLE balance_snapshots (
    snapshot_id     INTEGER PRIMARY KEY,
    account_id      INTEGER NOT NULL REFERENCES accounts (account_id),
    run_id          INTEGER REFERENCES sync_runs (run_id),
    service         TEXT NOT NULL,
    as_of_date      TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    balance_cents   INTEGER NOT NULL,
    available_cents INTEGER,
    currency        TEXT NOT NULL,
    signs_proven    INTEGER NOT NULL,
    holding_count   INTEGER,
    CONSTRAINT balance_service_is_known
        CHECK (service IN ('simplefin', 'enable_banking', 'schwab_api')),
    CONSTRAINT as_of_date_is_iso CHECK (date(as_of_date) IS as_of_date),
    CONSTRAINT currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]'),
    CONSTRAINT signs_proven_is_yes_or_no CHECK (signs_proven IN (0, 1)),
    CONSTRAINT holding_count_not_negative
        CHECK (holding_count IS NULL OR holding_count >= 0),
    UNIQUE (run_id, account_id)
) STRICT;

CREATE INDEX balance_snapshots_by_account_date
    ON balance_snapshots (account_id, as_of_date);

-- One share, fund or cash position in one account at one sync. Shares are whole numbers
-- of 0.00000001, so a part of a share stays exact. `symbol` may be the empty text ''.
-- `signs_proven` is also 0 when the balance of a brokerage account could not be read.
CREATE TABLE holding_snapshots (
    holding_id                INTEGER PRIMARY KEY,
    account_id                INTEGER NOT NULL REFERENCES accounts (account_id),
    run_id                    INTEGER REFERENCES sync_runs (run_id),
    service                   TEXT NOT NULL,
    as_of_date                TEXT NOT NULL,
    fetched_at                TEXT NOT NULL,
    position                  INTEGER NOT NULL,
    symbol                    TEXT NOT NULL,
    description               TEXT NOT NULL,
    shares_hundred_millionths INTEGER NOT NULL,
    market_value_cents        INTEGER NOT NULL,
    cost_basis_cents          INTEGER,
    currency                  TEXT NOT NULL,
    signs_proven              INTEGER NOT NULL,
    CONSTRAINT holding_service_is_known
        CHECK (service IN ('simplefin', 'enable_banking', 'schwab_api')),
    CONSTRAINT as_of_date_is_iso CHECK (date(as_of_date) IS as_of_date),
    CONSTRAINT position_starts_at_one CHECK (position >= 1),
    CONSTRAINT currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]'),
    CONSTRAINT signs_proven_is_yes_or_no CHECK (signs_proven IN (0, 1)),
    UNIQUE (run_id, account_id, position)
) STRICT;

CREATE INDEX holding_snapshots_by_account_date
    ON holding_snapshots (account_id, as_of_date);

CREATE TRIGGER balance_snapshots_are_read_only
BEFORE UPDATE ON balance_snapshots
BEGIN
    SELECT RAISE(ABORT, 'saved balances are never changed');
END;

CREATE TRIGGER balance_snapshots_are_kept
BEFORE DELETE ON balance_snapshots
BEGIN
    SELECT RAISE(ABORT, 'saved balances are never deleted');
END;

CREATE TRIGGER holding_snapshots_are_read_only
BEFORE UPDATE ON holding_snapshots
BEGIN
    SELECT RAISE(ABORT, 'saved holdings are never changed');
END;

CREATE TRIGGER holding_snapshots_are_kept
BEFORE DELETE ON holding_snapshots
BEGIN
    SELECT RAISE(ABORT, 'saved holdings are never deleted');
END;

-- Why a sync could not save an account's snapshot, or a part of it. Fixed words only,
-- never text from the service.
CREATE TABLE snapshot_problems (
    run_id     INTEGER NOT NULL REFERENCES sync_runs (run_id),
    account_id INTEGER NOT NULL REFERENCES accounts (account_id),
    problem    TEXT NOT NULL,
    CONSTRAINT snapshot_problem_is_known CHECK (problem IN (
        'balance_unreadable', 'currency_differs', 'holdings_unreadable',
        'holdings_missing', 'save_failed')),
    PRIMARY KEY (run_id, account_id, problem)
) STRICT;

-- How fetching exchange rates after one sync went. `failed_currencies` holds codes with
-- commas between them, or ''.
CREATE TABLE rate_fetches (
    run_id            INTEGER PRIMARY KEY REFERENCES sync_runs (run_id),
    finished_at       TEXT NOT NULL,
    rates_stored      INTEGER NOT NULL,
    failed            INTEGER NOT NULL,
    failed_currencies TEXT NOT NULL,
    CONSTRAINT rates_stored_not_negative CHECK (rates_stored >= 0),
    CONSTRAINT failed_is_yes_or_no CHECK (failed IN (0, 1))
) STRICT;

-- A *consent* is one bank's permission to read balances and transactions until
-- `valid_until`. Logging in again renews the same row. `withdrawn_at` is set when the
-- permission stopped before that day. All three times are in UTC.
CREATE TABLE bank_consents (
    consent_id   INTEGER PRIMARY KEY,
    service      TEXT NOT NULL,
    bank_name    TEXT NOT NULL,
    country      TEXT NOT NULL,
    given_at     TEXT NOT NULL,
    valid_until  TEXT NOT NULL,
    withdrawn_at TEXT,
    CONSTRAINT consent_service_is_known CHECK (service = 'enable_banking'),
    CONSTRAINT bank_name_not_empty CHECK (length(trim(bank_name)) > 0),
    CONSTRAINT country_is_two_capitals CHECK (country GLOB '[A-Z][A-Z]'),
    CONSTRAINT given_at_is_utc
        CHECK (given_at GLOB '????-??-??T??:??:??+00:00'),
    CONSTRAINT valid_until_is_utc
        CHECK (valid_until GLOB '????-??-??T??:??:??+00:00'),
    CONSTRAINT withdrawn_at_is_utc
        CHECK (withdrawn_at IS NULL
               OR withdrawn_at GLOB '????-??-??T??:??:??+00:00'),
    UNIQUE (service, bank_name, country)
) STRICT;

-- One account that a consent covers. The service gives each account two ids:
--   service_account_id  the lasting one, which `account_links` holds.
--   request_id          the one requests must use. It changes at every login.
-- `label` is the name of the bank's product, never an account number or a holder's name.
CREATE TABLE consent_accounts (
    consent_account_id INTEGER PRIMARY KEY,
    consent_id         INTEGER NOT NULL REFERENCES bank_consents (consent_id),
    service_account_id TEXT NOT NULL,
    request_id         TEXT NOT NULL,
    label              TEXT NOT NULL,
    currency           TEXT NOT NULL,
    kind               TEXT NOT NULL,
    CONSTRAINT service_account_id_not_empty
        CHECK (length(trim(service_account_id)) > 0),
    CONSTRAINT request_id_not_empty CHECK (length(trim(request_id)) > 0),
    CONSTRAINT label_not_empty CHECK (length(trim(label)) > 0),
    CONSTRAINT currency_is_three_capitals CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    CONSTRAINT account_kind_is_known
        CHECK (kind IN ('CACC', 'CARD', 'CASH', 'LOAN', 'OTHR', 'SVGS')),
    UNIQUE (consent_id, service_account_id)
) STRICT;


-- BALANCES TYPED BY HAND, AND SAVINGS -----------------------------------------------

-- What an account was worth at the end of one day, typed from an old statement. Python
-- checks what needs the account: the currency is the account's, and a brokerage account
-- is never below zero.
CREATE TABLE past_values (
    past_value_id INTEGER PRIMARY KEY,
    account_id    INTEGER NOT NULL REFERENCES accounts (account_id),
    value_date    TEXT NOT NULL,
    value_cents   INTEGER NOT NULL,
    currency      TEXT NOT NULL,
    entered_at    TEXT NOT NULL,
    CONSTRAINT value_date_is_iso CHECK (date(value_date) IS value_date),
    CONSTRAINT currency_is_three_capitals
        CHECK (length(currency) = 3 AND currency GLOB '[A-Z][A-Z][A-Z]'),
    CONSTRAINT entered_at_is_not_empty CHECK (length(entered_at) > 0),
    UNIQUE (account_id, value_date)
) STRICT;

-- How a brokerage account is divided into money for current use and savings. No row means
-- "not divided yet". The percentage is kept when the method changes, in case the user
-- changes back.
CREATE TABLE account_splits (
    account_id      INTEGER PRIMARY KEY REFERENCES accounts (account_id),
    method          TEXT NOT NULL,
    savings_percent INTEGER,
    saved_at        TEXT NOT NULL,
    CONSTRAINT split_method_is_known CHECK (method IN ('holdings', 'percentage')),
    CONSTRAINT savings_percent_is_0_to_100
        CHECK (savings_percent IS NULL OR savings_percent BETWEEN 0 AND 100),
    CONSTRAINT percentage_needs_a_percent
        CHECK (method <> 'percentage' OR savings_percent IS NOT NULL),
    CONSTRAINT split_saved_at_is_not_empty CHECK (length(saved_at) > 0)
) STRICT;

-- What the user marked each holding as. A holding is known by its symbol, or by its name
-- if it has none. Cash the bank does not list has a mark of its own, of the kind 'cash'.
-- `after_holding_id` is the newest saved holding at the moment of marking. The mark ends
-- when a LATER sync lists the holding as worth nothing. Numbers are compared, not times,
-- so a clock that was changed cannot confuse them.
CREATE TABLE holding_marks (
    account_id       INTEGER NOT NULL REFERENCES accounts (account_id),
    holding_kind     TEXT NOT NULL,
    holding_key      TEXT NOT NULL,
    purpose          TEXT NOT NULL,
    after_holding_id INTEGER NOT NULL,
    saved_at         TEXT NOT NULL,
    CONSTRAINT holding_kind_is_known
        CHECK (holding_kind IN ('symbol', 'name', 'cash')),
    CONSTRAINT only_cash_has_no_key
        CHECK ((holding_kind = 'cash') = (holding_key = '')),
    CONSTRAINT holding_key_has_no_spaces_around
        CHECK (holding_key = trim(holding_key)),
    CONSTRAINT mark_purpose_is_known
        CHECK (purpose IN ('current_use', 'savings')),
    CONSTRAINT after_holding_id_not_negative CHECK (after_holding_id >= 0),
    CONSTRAINT mark_saved_at_is_not_empty CHECK (length(saved_at) > 0),
    PRIMARY KEY (account_id, holding_kind, holding_key)
) STRICT;


-- WHAT THE APP REMEMBERS OF ITS OWN -------------------------------------------------

-- Shops for which the user said "Don't ask again" when Review offered to file the shop's
-- other rows the same way. The key is the shop's name as the app compares shops.
CREATE TABLE shops_not_offered (
    shop_key   TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    CONSTRAINT shop_key_is_clean CHECK (shop_key <> '' AND shop_key = trim(shop_key))
) STRICT;

-- The switches of the Settings page. Their names are in `finance/settings.py`. They are
-- not checked here, so a later switch needs no change of the layout.
CREATE TABLE app_switches (
    name  TEXT PRIMARY KEY,
    is_on INTEGER NOT NULL,
    CONSTRAINT switch_has_a_name CHECK (name <> ''),
    CONSTRAINT switch_is_a_flag CHECK (is_on IN (0, 1))
) STRICT;

-- Only the shortcut keys that the user changed; `finance/shortcuts.py` has the others.
CREATE TABLE shortcut_keys (
    action TEXT PRIMARY KEY,
    key    TEXT NOT NULL UNIQUE,
    CONSTRAINT shortcut_has_an_action CHECK (action <> ''),
    CONSTRAINT shortcut_key_is_usable CHECK (length(key) BETWEEN 1 AND 20)
) STRICT;


-- THE ROWS A NEW DATABASE STARTS WITH -----------------------------------------------

-- One person, whose name can be changed on Settings. The trigger above adds the set.
INSERT INTO people (person_id, name, color_family, position)
VALUES ('p1', 'Me', 'green', 1);

INSERT INTO everybody_since (first_transaction_id, set_id) VALUES (1, 'p1');

INSERT INTO refund_categories (name) VALUES ('Refunds & Rewards');

INSERT INTO app_settings (key, value)
VALUES ('monthly_default_category', 'uncategorized');

INSERT INTO app_switches (name, is_on)
VALUES ('offer_same_shop', 1), ('keyboard_shortcuts', 1);

-- The number of this layout. The next change of the layout is number 32.
PRAGMA user_version = 31;

COMMIT;
