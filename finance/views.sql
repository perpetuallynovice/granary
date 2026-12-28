-- The effective-transactions view for the app, and the view it is
-- built on.
--
-- There are two views, one on top of the other:
--   v_transactions_before_links  every row and piece with its category, people,
--                                place and so on, each on its own
--   v_effective_transactions     the same rows, with every linked refund counting
--                                where its purchase counts. EVERY report reads this
--                                one. The few readers of the first view say why.
--
-- This lives apart from `schema.sql` because it must be recreated AFTER the
-- changes of the layout: it reads columns that such a change may add (`account_type`,
-- `money_in_kind`, `item_links`). A view stores no data, so dropping and
-- recreating it on every start loses nothing, and a corrected definition
-- takes effect at once. `db.create_schema` runs this file last.

BEGIN;

-- A view is a saved query that behaves like a table. Every report reads this
-- kind of view, so a split receipt is never counted twice: an unsplit transaction
-- appears once, and a split transaction appears only as its pieces.
-- COALESCE(a, b, c) returns the first value that is not NULL.
--
-- Money in, and the parts of a receipt:
--   account_name, account_type  the account's name and type
--   item_id, item_name, item_role
--                               the item this row is linked to (or NULL)
--   money_in_kind               'refund' or 'income' for money coming in
--   original_amount_cents       the bank row's own amount
--   piece_count                 how many pieces a split receipt has
--   has_split_history           1 when this receipt has ever been broken up
--                               (always 1 for a piece), so a screen can say
--                               "was split before"
-- The original bank row is never changed. `original_amount_cents` and
-- `piece_count` are how a screen can say "piece 1 of 2 of a 120.00 receipt".
-- A whole row reads its own link to an item (`split_id IS NULL`); each piece reads
-- ITS OWN link (`l.split_id = s.split_id`), so two pieces of one receipt can
-- belong to different items.
--
-- Rules and transfer pairs are worked out here every time the view is read. Nothing
-- is written onto the rows, so deleting a rule or a pair is a clean undo:
--   category_source        where `category` came from (the full list is below,
--                          under "The category order")
--   rule_id, rule_pattern  the rule that decided the category (or NULL)
--   transfer_pair_id       the confirmed transfer pair this row is in (or NULL)
--   transfer_partner_id    the other row of that pair
--   transfer_made_by       'detected' or 'user'
--   partner_txn_date, partner_account_name
--                          the other row's date and account, so a screen can
--                          say "paired with 2025-01-25 in Ana's Card" without
--                          reading any raw table
--   partner_owner          the owner (a set of people) of the account holding the
--                          other half of the pair
-- Pieces of a split receipt are never transfers, so their transfer columns
-- are always NULL.
--
-- Brokerage transfers: a bank row can be paired with a brokerage
-- cash movement (money sent to or received from a brokerage or retirement
-- account). That row still gets `category = 'transfer'`, `transfer_pair_id`,
-- and `transfer_made_by`, so it leaves spending and income. But its partner is
-- NOT a bank row, so `transfer_partner_id`, `partner_txn_date`,
-- `partner_account_name`, and `partner_owner` are NULL here. This view never
-- reads `investment_activity` (brokerage history never counts as spending or
-- income); `finance/queries.py` names the brokerage partner separately.
--
-- Whose money and whose cost:
--   funded_by   who the row's money really counts toward, when that is not
--               the payer (NULL means the payer). Set on the receipt's
--               override, so every piece of a split receipt shares it.
--   for_people  the set of people a cost is for: the piece's own choice, then the
--               receipt's, then everybody. Who "everybody" is depends on when the row
--               was stored: the table `everybody_since` says from which transaction
--               number on it was whom (`finance/everybody.py` writes it). So somebody
--               who joins later gets no share of older costs. It has nothing to do
--               with the older `for_whom`, which no figure uses.
--
-- The Map:
--   place_id, place_name  where the row happened. A place correction on the
--                         row wins (for a piece: its own, then the receipt's);
--                         otherwise the payer's stay covering the date; else
--                         NULL. Nothing is stored: a new stay or correction
--                         takes effect at the next read. There is no "today"
--                         in this file, so an open stay covers every later date.
--   place_source          'correction', 'stay', or NULL
--   omit_from_map         1 when the Map should leave the row out (a piece's
--                         own "No location" setting, then the receipt's, then 0)
--   flight_id             the flight a whole row (or this piece) paid for
-- A rule can be limited to a place: it matches the row's place or that
-- place's parent (a rule on a country matches its cities, not the reverse).
--
-- Groups and the Review page:
--   category_group  the category's group from the `categories` table, or
--                   'Transfer' / 'Uncategorized' for the two built-in names,
--                   or 'No group' for a name that is not in the list (an old
--                   rule or choice made before the list existed)
--   is_monthly      1 when the row is in a monthly series found by
--                   `finance/recurring.py` (stored in `monthly_charges`)
--   needs_review    1 when the row waits on the Review page
--   review_reason   why: 'rule' (its rule asks for review), 'monthly' (a
--                   monthly charge no rule names), 'none' (no category at
--                   all), or NULL when nothing is waiting
--
-- THE CATEGORY ORDER. The first of these that applies decides the row:
--
--   order                              category_source   waits on Review?
--   1. a choice made by hand           'hand'            no
--   2. a confirmed transfer            'transfer'        no
--   3. the best matching rule          'rule', or 'monthly' for a monthly charge
--                                                        if the rule asks for it
--   4. shop memory                     'remembered'      no
--   5. Claude, for a shop it knows     'claude'          no
--   6. a monthly charge: the default   'monthly'         yes
--      category chosen in Settings
--   7. nothing: 'uncategorized'        'none'            yes
--
-- A piece of a split receipt has the same order without 2 and 6.
--
-- Why shop memory comes BEFORE Claude and the monthly charge: your own earlier
-- choice for the same shop is stronger evidence than a suggestion, or than "it
-- repeats". Why Claude sits BELOW the rules: a rule that sends rows to Review
-- keeps its category and keeps waiting. Why Claude sits ABOVE the monthly charge: a
-- streaming charge Claude knows should stop waiting.
--
-- Shop memory and Claude's suggestions are stored in `category_suggestions`
-- (written by `finance/shop_memory.py` and by the local MCP server; this view never
-- writes). Because the order is worked out on every read, a hand choice, a new rule
-- or a new transfer pair wins at once, with nothing to run again. A piece reads its
-- OWN stored rows, never the receipt's.
--
-- Columns that came with them:
--   bank_category    the bank's own category text, or NULL (a piece shows its
--                    receipt's)
--   claude_category, claude_note, claude_knows_merchant, claude_clue,
--   claude_saved_at, claude_how_decided
--                    Claude's stored suggestion as it is, whatever decided the row
--                    (NULL without one; `claude_how_decided` is also NULL for an
--                    older suggestion, from when Claude gave no reason)
-- The texts 'memory', 'claude', 'remembered', 'name', 'note', 'place' and
-- 'surrounding_rows' must match `finance/shop_memory.py`,
-- `finance/claude_suggestions.py` and `finance/queries.py` (tests check it).
--
-- A RULE'S DIRECTION. A rule may be limited to money in or money out
-- (`rules.direction`: NULL for both, 'in' or 'out'). The rule joins test it against
-- the sign of the row's amount (a piece uses its receipt's sign), and a
-- direction-limited rule beats an otherwise equal general one.
--
-- REFUND OR INCOME. `money_in_kind` is worked out once, here, so every query gets the
-- same answer. The first line that applies wins:
--      1. money out (or nothing) is not money in            -> NULL
--      2. the row is a linked resale                        -> 'income'
--      3. a money-in kind was set by hand on the row        -> that kind
--      4. category is one of the refund categories          -> 'refund'
--      5. credit-card account                               -> 'refund'
--      6. anything else                                     -> 'income'
-- Lines 4-6 need the row's FINAL category, which SQL cannot use inside the
-- same SELECT list that works it out. So each half names its answer for
-- lines 1-3 and 5-6 `kind_before_category`, adds `kind_is_default` (1 when
-- the answer came from line 5 or 6: the account's type alone decided), and the
-- final SELECT applies line 4.
--
-- LEFT OUT, in both halves below (one lists whole rows, the other the pieces of
-- receipts):
--   * a bank row that `finance/duplicates.py` marked as a possible duplicate of a row
--     that arrived another way (a mark in `possible_duplicates`, status 'waiting' or
--     'confirmed'). The matched row stays. A mark that the user answered with "keep
--     both" hides nothing.
--   * a row with a mark in `deleted_transactions`: one the user deleted, or a later
--     copy of one.
-- Because they are missing here, no figure, page, transfer search, shop memory or MCP
-- reply has to think of them.
--
-- CHOICES FROM SETTINGS. The view names no category of the list. The refund
-- categories are read from the table `refund_categories`, and the category a
-- monthly charge gets when nothing else decides it from `app_settings`. Both are
-- looked up on every read, so a changed setting counts for past months at once,
-- and changing it back restores every figure. `finance/settings.py` writes them.
--
-- EXTRA CATEGORIES. `category` is the row's one PRIMARY category, and every total
-- reads only that. Beside it stand:
--   extra_categories  the other categories the row belongs to, as a JSON list (text
--                     such as ["Subscriptions"]; [] when there are none). A list,
--                     not one row per category: a second row would count the amount
--                     twice.
--   extras_source     'hand' (a list set on this row, also an empty one), 'rule', or
--                     NULL when there are none
--   matching_rule_id  the rule that matches the row, whoever decided its category
-- Which list counts, first line that applies:
--   1. the primary is 'transfer' or 'uncategorized'          none
--   2. a list set by hand on this row (or on this piece)     that list
--   3. a piece with a category of its own                    none: the receipt was
--                                                            split because only part
--                                                            belongs there
--   4. a piece: a list set by hand on its receipt            that list
--   5. a rule matches the row, whatever decided its category the rule's extras
-- The primary is then left out, so a row never shows one category twice.
-- `finance/extra_categories.py` writes the lists.
DROP VIEW IF EXISTS v_refunds_when_they_arrived;
DROP VIEW IF EXISTS v_effective_transactions;
DROP VIEW IF EXISTS v_transactions_before_links;

CREATE VIEW v_transactions_before_links AS
-- A CTE (common table expression) is a named sub-result at the top of a
-- query. MATERIALIZED makes SQLite work it out once per query, so each rule's
-- text is lowercased once instead of once per row (0.26 s instead of 0.47 s
-- for 10,000 rows and 100 rules). `tests/test_view_speed.py` holds the measured times.
WITH lowered_rules AS MATERIALIZED (
    SELECT rule_id, lower(pattern) AS match_text, pattern, category, account_id,
           place_id, needs_review, direction
    FROM rules
),
-- The same idea for the bank descriptions: each is lowercased once per
-- query, instead of once for every rule it is compared with.
lowered_descriptions AS MATERIALIZED (
    SELECT transaction_id, lower(description) AS match_text
    FROM transactions
),
-- `resolved` holds the two halves below (whole rows, then pieces) as one
-- list. The final SELECT at the bottom adds `category_group` to every row
-- with ONE join to `categories`, instead of repeating that join in each half.
resolved AS (
-- Half 1: transactions with no pieces, with overrides applied.
SELECT
    t.transaction_id,
    NULL AS split_id,
    NULL AS piece_number,
    t.account_id,
    a.owner,
    t.txn_date,
    t.amount_cents,
    t.currency,
    t.description,
    t.source,
    -- The category: the first line that applies wins.
    CASE
        -- 1. A change made by hand always wins. A stored 'uncategorized' is a
        -- hand choice too (it says "leave this one alone").
        WHEN o.category IS NOT NULL THEN o.category
        -- 2. A confirmed transfer between the household's own accounts.
        WHEN COALESCE(pair_out.pair_id, pair_in.pair_id) IS NOT NULL THEN 'transfer'
        -- 3. The best matching rule (a monthly row takes its rule's category).
        WHEN r.rule_id IS NOT NULL THEN r.category
        -- 4. Shop memory: this shop was given one category before.
        WHEN memory.category IS NOT NULL THEN memory.category
        -- 5. Claude knows this shop.
        WHEN cs.knows_merchant = 1 THEN cs.category
        -- 6. A monthly charge that nothing above names: the category chosen in
        -- Settings. The small query does not depend on the row, so SQLite runs it
        -- once per read.
        WHEN m.transaction_id IS NOT NULL THEN (
            SELECT value FROM app_settings WHERE key = 'monthly_default_category'
        )
        -- 7. Nothing decided it.
        ELSE 'uncategorized'
    END AS category,
    o.notes AS notes,
    COALESCE(o.for_whom, 'shared') AS for_whom,
    COALESCE(o.paid_by, a.owner) AS paid_by,
    o.funded_by AS funded_by,
    a.name AS account_name,
    a.account_type,
    l.item_id,
    l.role AS item_role,
    i.name AS item_name,
    EXISTS (
        SELECT 1 FROM split_versions AS v
        WHERE v.transaction_id = t.transaction_id
    ) AS has_split_history,
    CASE
        -- Money out (or nothing) is not money coming in.
        WHEN t.amount_cents <= 0 THEN NULL
        -- A resale is income, whatever else is set.
        WHEN l.role = 'sale' THEN 'income'
        -- A change made on this one row.
        WHEN o.money_in_kind IS NOT NULL THEN o.money_in_kind
        -- On a credit card, money in is normally a refund.
        WHEN a.account_type = 'credit_card' THEN 'refund'
        -- Anywhere else it is income.
        ELSE 'income'
    END AS kind_before_category,
    -- 1 when the line above was one of the last two (the account's default),
    -- which the refund-category line in the final SELECT may override.
    CASE
        WHEN t.amount_cents <= 0 THEN 0
        WHEN l.role = 'sale' THEN 0
        WHEN o.money_in_kind IS NOT NULL THEN 0
        ELSE 1
    END AS kind_is_default,
    t.amount_cents AS original_amount_cents,
    NULL AS piece_count,
    -- Where the category came from, in the same order as the CASE above.
    CASE
        WHEN o.category IS NOT NULL THEN 'hand'
        WHEN COALESCE(pair_out.pair_id, pair_in.pair_id) IS NOT NULL THEN 'transfer'
        -- A rule decided: a monthly row it names still says 'monthly'.
        WHEN r.rule_id IS NOT NULL THEN
            CASE WHEN m.transaction_id IS NOT NULL THEN 'monthly' ELSE 'rule' END
        WHEN memory.category IS NOT NULL THEN 'remembered'
        WHEN cs.knows_merchant = 1 THEN 'claude'
        WHEN m.transaction_id IS NOT NULL THEN 'monthly'
        ELSE 'none'
    END AS category_source,
    -- The deciding rule is named only when the rule really decided.
    CASE WHEN o.category IS NULL
              AND COALESCE(pair_out.pair_id, pair_in.pair_id) IS NULL
         THEN r.rule_id END AS rule_id,
    CASE WHEN o.category IS NULL
              AND COALESCE(pair_out.pair_id, pair_in.pair_id) IS NULL
         THEN r.pattern END AS rule_pattern,
    -- Is this row in a monthly series (whatever decided its category)?
    CASE WHEN m.transaction_id IS NOT NULL THEN 1 ELSE 0 END AS is_monthly,
    -- Does it wait on the Review page? A hand choice or a confirmed transfer
    -- never waits. Otherwise: a rule decides (its own review flag), a remembered
    -- shop or one Claude knows does not wait, and everything else waits.
    CASE
        WHEN o.category IS NOT NULL THEN 0
        WHEN COALESCE(pair_out.pair_id, pair_in.pair_id) IS NOT NULL THEN 0
        WHEN r.rule_id IS NOT NULL THEN r.needs_review
        WHEN memory.category IS NOT NULL THEN 0
        WHEN cs.knows_merchant = 1 THEN 0
        ELSE 1
    END AS needs_review,
    -- Why it waits (NULL when it does not), in the same order.
    CASE
        WHEN o.category IS NOT NULL THEN NULL
        WHEN COALESCE(pair_out.pair_id, pair_in.pair_id) IS NOT NULL THEN NULL
        WHEN r.rule_id IS NOT NULL THEN CASE WHEN r.needs_review = 1 THEN 'rule' END
        WHEN memory.category IS NOT NULL THEN NULL
        WHEN cs.knows_merchant = 1 THEN NULL
        WHEN m.transaction_id IS NOT NULL THEN 'monthly'
        ELSE 'none'
    END AS review_reason,
    COALESCE(pair_out.pair_id, pair_in.pair_id) AS transfer_pair_id,
    COALESCE(pair_out.in_transaction_id, pair_in.out_transaction_id)
        AS transfer_partner_id,
    COALESCE(pair_out.made_by, pair_in.made_by) AS transfer_made_by,
    partner.txn_date AS partner_txn_date,
    partner_account.name AS partner_account_name,
    partner_account.owner AS partner_owner,
    row_place.place_id AS place_id,
    row_place.name AS place_name,
    CASE
        WHEN o.place_id IS NOT NULL THEN 'correction'
        WHEN row_place.place_id IS NOT NULL THEN 'stay'
    END AS place_source,
    COALESCE(o.omit_from_map, 0) AS omit_from_map,
    fl.flight_id AS flight_id,
    t.bank_category AS bank_category,
    -- Claude's stored suggestion, as saved, whatever decided the row.
    cs.category AS claude_category,
    cs.note AS claude_note,
    cs.knows_merchant AS claude_knows_merchant,
    cs.deciding_clue AS claude_clue,
    cs.saved_at AS claude_saved_at,
    cs.how_decided AS claude_how_decided,
    -- Whose list of extra categories counts (see the header). `matching_rule_id` is
    -- the rule that matches, also when a hand choice decided the category.
    CASE WHEN o.extras_by_hand = 1 THEN 'row' WHEN r.rule_id IS NOT NULL THEN 'rule' END
        AS extras_from,
    r.rule_id AS matching_rule_id,
    o.for_people AS chosen_for_people
FROM transactions AS t
JOIN accounts AS a ON a.account_id = t.account_id
LEFT JOIN overrides AS o ON o.transaction_id = t.transaction_id
-- What shop memory remembered for this whole row, if anything (pieces have their
-- own, in half 2). A partial unique index keeps this to one row. The text
-- `source = 'memory'` must match the index in `schema.sql`, or SQLite cannot use
-- it and the view gets several times slower.
LEFT JOIN category_suggestions AS memory
    ON memory.transaction_id = t.transaction_id AND memory.split_id IS NULL
   AND memory.source = 'memory'
-- Claude's stored suggestion for this whole row, if there is one (a second
-- partial unique index keeps this to one row too).
LEFT JOIN category_suggestions AS cs
    ON cs.transaction_id = t.transaction_id AND cs.split_id IS NULL
   AND cs.source = 'claude'
-- The monthly series this row belongs to, if `finance/recurring.py` found one.
LEFT JOIN monthly_charges AS m ON m.transaction_id = t.transaction_id
-- A whole row's own link (pieces have theirs, in half 2).
LEFT JOIN item_links AS l
    ON l.transaction_id = t.transaction_id AND l.split_id IS NULL
LEFT JOIN items AS i ON i.item_id = l.item_id
LEFT JOIN flight_links AS fl
    ON fl.transaction_id = t.transaction_id AND fl.split_id IS NULL
JOIN lowered_descriptions AS ld ON ld.transaction_id = t.transaction_id
-- The row's place: its own correction, else the stay that covers its date.
-- This comes BEFORE the rule join because a place-scoped rule must see it.
-- Stay choice. Who paid and who stayed are both sets of people
-- (`person_set_members`), and a stay counts when somebody is in both. When
-- several people paid together, stays of exactly those people go first; one
-- person alone has no such preference. Then comes the latest start date, then a
-- city before a country, then the lowest stay id so the answer is always the
-- same.
LEFT JOIN places AS row_place ON row_place.place_id = COALESCE(
    o.place_id,
    (
        SELECT st.place_id
        FROM stays AS st
        JOIN places AS stay_place ON stay_place.place_id = st.place_id
        WHERE st.start_date <= t.txn_date
          AND (st.end_date IS NULL OR st.end_date >= t.txn_date)
          AND (st.person = COALESCE(o.paid_by, a.owner)
               OR EXISTS (
                   SELECT 1
                   FROM person_set_members AS payer
                   JOIN person_set_members AS guest
                       ON guest.person_id = payer.person_id
                   WHERE payer.set_id = COALESCE(o.paid_by, a.owner)
                     AND guest.set_id = st.person
               ))
        ORDER BY (st.person <> COALESCE(o.paid_by, a.owner)
                  AND (SELECT COUNT(*) FROM person_set_members AS payer
                       WHERE payer.set_id = COALESCE(o.paid_by, a.owner)) > 1),
                 st.start_date DESC,
                 stay_place.parent_id IS NULL,
                 st.stay_id
        LIMIT 1
    )
)
-- The winning rule. A correlated subquery is a small query that runs once per
-- row and can see that row's columns. `instr` finds plain text inside text, so
-- `%` and `_` in a rule mean nothing special (unlike LIKE); it is the cheap
-- pre-check that rules out almost every rule. Only when it finds the text does
-- `rule_matches` (a Python function registered by `db.connect()`, see
-- `finance/word_match.py`) check that the match is on WHOLE WORDS, so `REWE`
-- does not catch `BREWER`. The check is written as CASE, not AND, because
-- SQLite may run the parts of an AND in any order, and Python must be called
-- only for the few pairs `instr` let through. The ORDER BY says: a rule for
-- this row's place and account beats a more general one, then the longer
-- text, then the older rule. A rule limited to money in or out
-- also needs the row's amount to go that way, and beats an
-- otherwise equal rule with no direction.
LEFT JOIN lowered_rules AS r ON r.rule_id = (
    SELECT lr.rule_id
    FROM lowered_rules AS lr
    WHERE CASE WHEN instr(ld.match_text, lr.match_text) > 0
               THEN rule_matches(t.description, lr.pattern) ELSE 0 END = 1
      AND (lr.account_id IS NULL OR lr.account_id = t.account_id)
      AND (lr.place_id IS NULL
           OR lr.place_id = row_place.place_id
           OR lr.place_id = row_place.parent_id)
      AND (lr.direction IS NULL
           OR (lr.direction = 'out' AND t.amount_cents < 0)
           OR (lr.direction = 'in' AND t.amount_cents > 0))
    ORDER BY lr.place_id IS NULL, lr.account_id IS NULL, lr.direction IS NULL,
             length(lr.match_text) DESC, lr.rule_id
    LIMIT 1
)
-- The confirmed pair this row is in: one join where it is the money-out side
-- and one where it is the money-in side (each uses a partial index; one join
-- with OR would not).
LEFT JOIN transfer_pairs AS pair_out
    ON pair_out.out_transaction_id = t.transaction_id
   AND pair_out.status = 'confirmed'
LEFT JOIN transfer_pairs AS pair_in
    ON pair_in.in_transaction_id = t.transaction_id
   AND pair_in.status = 'confirmed'
LEFT JOIN transactions AS partner
    ON partner.transaction_id =
       COALESCE(pair_out.in_transaction_id, pair_in.out_transaction_id)
LEFT JOIN accounts AS partner_account ON partner_account.account_id = partner.account_id
WHERE NOT EXISTS (
    SELECT 1 FROM transaction_splits AS s
    WHERE s.parent_transaction_id = t.transaction_id
)
-- A row marked as a possible duplicate (waiting or confirmed)
-- is left out. The texts must match `duplicates.HIDING_STATUSES`.
AND NOT EXISTS (
    SELECT 1 FROM possible_duplicates AS pd
    WHERE pd.transaction_id = t.transaction_id
      AND pd.status IN ('waiting', 'confirmed')
)
-- A row the user deleted, and a later copy of one, is left out.
AND NOT EXISTS (
    SELECT 1 FROM deleted_transactions AS gone
    WHERE gone.transaction_id = t.transaction_id
)
UNION ALL
-- Half 2: the pieces of split transactions, using the parent's date,
-- account, currency, description, override, and item link. A piece keeps its
-- own amount (which has the parent's sign). The parent itself is not listed.
SELECT
    t.transaction_id,
    s.split_id,
    s.piece_number,
    t.account_id,
    a.owner,
    t.txn_date,
    s.amount_cents,
    t.currency,
    t.description,
    t.source,
    -- Piece category, then the receipt's own category (both by hand), then a rule
    -- matching the receipt's description, then the piece's remembered category,
    -- then Claude's, then nothing.
    CASE
        WHEN s.category IS NOT NULL THEN s.category
        WHEN o.category IS NOT NULL THEN o.category
        WHEN r.rule_id IS NOT NULL THEN r.category
        WHEN memory.category IS NOT NULL THEN memory.category
        WHEN cs.knows_merchant = 1 THEN cs.category
        ELSE 'uncategorized'
    END AS category,
    COALESCE(s.notes, o.notes) AS notes,
    COALESCE(s.for_whom, o.for_whom, 'shared') AS for_whom,
    COALESCE(o.paid_by, a.owner) AS paid_by,
    o.funded_by AS funded_by,
    a.name AS account_name,
    a.account_type,
    l.item_id,
    l.role AS item_role,
    i.name AS item_name,
    1 AS has_split_history,
    CASE
        -- Money out (or nothing) is not money coming in.
        WHEN s.amount_cents <= 0 THEN NULL
        -- A resale is income, whatever else is set.
        WHEN l.role = 'sale' THEN 'income'
        -- A change made on the parent row applies to every piece.
        WHEN o.money_in_kind IS NOT NULL THEN o.money_in_kind
        -- On a credit card, money in is normally a refund.
        WHEN a.account_type = 'credit_card' THEN 'refund'
        -- Anywhere else it is income.
        ELSE 'income'
    END AS kind_before_category,
    CASE
        WHEN s.amount_cents <= 0 THEN 0
        WHEN l.role = 'sale' THEN 0
        WHEN o.money_in_kind IS NOT NULL THEN 0
        ELSE 1
    END AS kind_is_default,
    t.amount_cents AS original_amount_cents,
    (
        SELECT COUNT(*) FROM transaction_splits AS s2
        WHERE s2.parent_transaction_id = t.transaction_id
    ) AS piece_count,
    CASE
        WHEN s.category IS NOT NULL OR o.category IS NOT NULL THEN 'hand'
        WHEN r.rule_id IS NOT NULL THEN 'rule'
        WHEN memory.category IS NOT NULL THEN 'remembered'
        WHEN cs.knows_merchant = 1 THEN 'claude'
        ELSE 'none'
    END AS category_source,
    CASE WHEN s.category IS NULL AND o.category IS NULL
         THEN r.rule_id END AS rule_id,
    CASE WHEN s.category IS NULL AND o.category IS NULL
         THEN r.pattern END AS rule_pattern,
    -- A piece is never part of a monthly series (only whole rows are).
    0 AS is_monthly,
    -- A piece waits on the Review page when a review rule decided it, or when
    -- nothing did. A hand choice (its own or the receipt's) never waits.
    CASE
        WHEN s.category IS NOT NULL OR o.category IS NOT NULL THEN 0
        WHEN r.rule_id IS NOT NULL THEN r.needs_review
        WHEN memory.category IS NOT NULL THEN 0
        WHEN cs.knows_merchant = 1 THEN 0
        ELSE 1
    END AS needs_review,
    CASE
        WHEN s.category IS NOT NULL OR o.category IS NOT NULL THEN NULL
        WHEN r.rule_id IS NOT NULL THEN CASE WHEN r.needs_review = 1 THEN 'rule' END
        WHEN memory.category IS NOT NULL THEN NULL
        WHEN cs.knows_merchant = 1 THEN NULL
        ELSE 'none'
    END AS review_reason,
    NULL AS transfer_pair_id,
    NULL AS transfer_partner_id,
    NULL AS transfer_made_by,
    NULL AS partner_txn_date,
    NULL AS partner_account_name,
    NULL AS partner_owner,
    row_place.place_id AS place_id,
    row_place.name AS place_name,
    CASE
        WHEN s.place_id IS NOT NULL OR o.place_id IS NOT NULL THEN 'correction'
        WHEN row_place.place_id IS NOT NULL THEN 'stay'
    END AS place_source,
    COALESCE(s.omit_from_map, o.omit_from_map, 0) AS omit_from_map,
    fl.flight_id AS flight_id,
    t.bank_category AS bank_category,
    -- Claude's stored suggestion, as saved, whatever decided the row.
    cs.category AS claude_category,
    cs.note AS claude_note,
    cs.knows_merchant AS claude_knows_merchant,
    cs.deciding_clue AS claude_clue,
    cs.saved_at AS claude_saved_at,
    cs.how_decided AS claude_how_decided,
    -- Whose list of extra categories counts: the piece's, nobody's when it has a
    -- category of its own, then the receipt's, then the matching rule's.
    CASE
        WHEN s.extras_by_hand = 1 THEN 'piece'
        WHEN s.category IS NOT NULL THEN NULL
        WHEN o.extras_by_hand = 1 THEN 'row'
        WHEN r.rule_id IS NOT NULL THEN 'rule'
    END AS extras_from,
    r.rule_id AS matching_rule_id,
    COALESCE(s.for_people, o.for_people) AS chosen_for_people
FROM transaction_splits AS s
JOIN transactions AS t ON t.transaction_id = s.parent_transaction_id
JOIN accounts AS a ON a.account_id = t.account_id
LEFT JOIN overrides AS o ON o.transaction_id = t.transaction_id
-- The piece's own remembered category and Claude suggestion, never the receipt's.
LEFT JOIN category_suggestions AS memory
    ON memory.split_id = s.split_id AND memory.source = 'memory'
LEFT JOIN category_suggestions AS cs
    ON cs.split_id = s.split_id AND cs.source = 'claude'
-- The piece's own link, not the receipt's.
LEFT JOIN item_links AS l ON l.split_id = s.split_id
LEFT JOIN items AS i ON i.item_id = l.item_id
-- The piece's own flight link, not the receipt's.
LEFT JOIN flight_links AS fl ON fl.split_id = s.split_id
-- The piece's place: its own correction, then the receipt's, then the stay
-- search from half 1.
LEFT JOIN places AS row_place ON row_place.place_id = COALESCE(
    s.place_id,
    o.place_id,
    (
        SELECT st.place_id
        FROM stays AS st
        JOIN places AS stay_place ON stay_place.place_id = st.place_id
        WHERE st.start_date <= t.txn_date
          AND (st.end_date IS NULL OR st.end_date >= t.txn_date)
          AND (st.person = COALESCE(o.paid_by, a.owner)
               OR EXISTS (
                   SELECT 1
                   FROM person_set_members AS payer
                   JOIN person_set_members AS guest
                       ON guest.person_id = payer.person_id
                   WHERE payer.set_id = COALESCE(o.paid_by, a.owner)
                     AND guest.set_id = st.person
               ))
        ORDER BY (st.person <> COALESCE(o.paid_by, a.owner)
                  AND (SELECT COUNT(*) FROM person_set_members AS payer
                       WHERE payer.set_id = COALESCE(o.paid_by, a.owner)) > 1),
                 st.start_date DESC,
                 stay_place.parent_id IS NULL,
                 st.stay_id
        LIMIT 1
    )
)
-- The same winning-rule search as in half 1, using the receipt's description
-- and account. Only split receipts reach this half (a handful of rows), so the
-- description is lowercased right here: joining `lowered_descriptions` would
-- make SQLite index every transaction just to find these few.
LEFT JOIN lowered_rules AS r ON r.rule_id = (
    SELECT lr.rule_id
    FROM lowered_rules AS lr
    WHERE CASE WHEN instr(lower(t.description), lr.match_text) > 0
               THEN rule_matches(t.description, lr.pattern) ELSE 0 END = 1
      AND (lr.account_id IS NULL OR lr.account_id = t.account_id)
      AND (lr.place_id IS NULL
           OR lr.place_id = row_place.place_id
           OR lr.place_id = row_place.parent_id)
      AND (lr.direction IS NULL
           OR (lr.direction = 'out' AND t.amount_cents < 0)
           OR (lr.direction = 'in' AND t.amount_cents > 0))
    ORDER BY lr.place_id IS NULL, lr.account_id IS NULL, lr.direction IS NULL,
             length(lr.match_text) DESC, lr.rule_id
    LIMIT 1
)
-- The same left-out test for the receipt (its parent row). A
-- marked row can hardly have pieces, but a hidden row must count nowhere.
WHERE NOT EXISTS (
    SELECT 1 FROM possible_duplicates AS pd
    WHERE pd.transaction_id = t.transaction_id
      AND pd.status IN ('waiting', 'confirmed')
)
-- A deleted receipt is left out with all its pieces.
AND NOT EXISTS (
    SELECT 1 FROM deleted_transactions AS gone
    WHERE gone.transaction_id = t.transaction_id
)
)
-- The group of each row's category. `transfer` and `uncategorized` are built
-- in, so they get fixed group names; a name that is not in the list (an old
-- rule or choice) gets 'No group', so such rows still count in every total.
-- These three texts must match `finance/categories.py` (a test checks it).
SELECT
    resolved.transaction_id,
    resolved.split_id,
    resolved.piece_number,
    resolved.account_id,
    resolved.owner,
    resolved.txn_date,
    resolved.amount_cents,
    resolved.currency,
    resolved.description,
    resolved.source,
    resolved.category,
    resolved.notes,
    resolved.for_whom,
    resolved.paid_by,
    resolved.funded_by,
    resolved.account_name,
    resolved.account_type,
    resolved.item_id,
    resolved.item_role,
    resolved.item_name,
    resolved.has_split_history,
    -- The money-in line for the refund categories (see the header).
    CASE
        WHEN resolved.kind_is_default = 1
             AND resolved.category IN (SELECT name FROM refund_categories)
            THEN 'refund'
        ELSE resolved.kind_before_category
    END AS money_in_kind,
    resolved.original_amount_cents,
    resolved.piece_count,
    resolved.category_source,
    resolved.rule_id,
    resolved.rule_pattern,
    resolved.is_monthly,
    resolved.needs_review,
    resolved.review_reason,
    resolved.transfer_pair_id,
    resolved.transfer_partner_id,
    resolved.transfer_made_by,
    resolved.partner_txn_date,
    resolved.partner_account_name,
    resolved.partner_owner,
    resolved.place_id,
    resolved.place_name,
    resolved.place_source,
    resolved.omit_from_map,
    resolved.flight_id,
    resolved.bank_category,
    resolved.claude_category,
    resolved.claude_note,
    resolved.claude_knows_merchant,
    resolved.claude_clue,
    resolved.claude_saved_at,
    resolved.claude_how_decided,
    CASE
        WHEN resolved.category = 'transfer' THEN 'Transfer'
        WHEN resolved.category = 'uncategorized' THEN 'Uncategorized'
        ELSE COALESCE(c.group_name, 'No group')
    END AS category_group,
    -- The extras. `json_group_array` collects the names of the small
    -- query below it into one list, in the order they were chosen.
    CASE
        WHEN resolved.category IN ('transfer', 'uncategorized') THEN '[]'
        WHEN resolved.extras_from = 'row' THEN (
            SELECT json_group_array(e.category ORDER BY e.position, e.extra_id)
            FROM extra_categories AS e
            WHERE e.transaction_id = resolved.transaction_id AND e.split_id IS NULL
              AND e.category <> resolved.category
        )
        WHEN resolved.extras_from = 'piece' THEN (
            SELECT json_group_array(e.category ORDER BY e.position, e.extra_id)
            FROM extra_categories AS e
            WHERE e.split_id = resolved.split_id AND e.category <> resolved.category
        )
        WHEN resolved.extras_from = 'rule' THEN (
            SELECT json_group_array(re.category ORDER BY re.position, re.category)
            FROM rule_extra_categories AS re
            WHERE re.rule_id = resolved.matching_rule_id
              AND re.category <> resolved.category
        )
        ELSE '[]'
    END AS extra_categories,
    -- The rule that matches the row, whatever decided its category. (`rule_id` above
    -- is only filled when the rule DECIDED it.)
    resolved.matching_rule_id,
    CASE
        WHEN resolved.category IN ('transfer', 'uncategorized') THEN NULL
        WHEN resolved.extras_from IN ('row', 'piece') THEN 'hand'
        WHEN resolved.extras_from = 'rule' AND EXISTS (
            SELECT 1 FROM rule_extra_categories AS re
            WHERE re.rule_id = resolved.matching_rule_id
              AND re.category <> resolved.category
        ) THEN 'rule'
    END AS extras_source,
    resolved.kind_is_default,
    -- Whom the cost is for: what was chosen, else everybody at the time.
    COALESCE(resolved.chosen_for_people, (
        SELECT since.set_id FROM everybody_since AS since
        WHERE since.first_transaction_id <= resolved.transaction_id
        ORDER BY since.first_transaction_id DESC
        LIMIT 1
    )) AS for_people
FROM resolved
LEFT JOIN categories AS c ON c.name = resolved.category;

-- The view every report reads: the rows above, with each linked refund
-- counting where its purchase counts.
--
-- A link WORKS when both rows are in the view above, neither has the category
-- 'transfer', and the refund was not sold as a resale. Then the refund takes its
-- category, people (whom it is for too), place, flight and item from the purchase, and it
-- is a refund, never income. Its date, amount, currency, account, owner and notes stay its own.
-- A link that does not work is ON HOLD: both rows count as if they were not linked.
--
-- New columns, after all those of the view above:
--   counts_on            the date the row COUNTS on: the purchase's for a working link,
--                        else its own `txn_date`. Totals and charts go by this one.
--                        `txn_date` stays the bank's date, which lists, balances and
--                        exchange rates need.
--   refund_link_id       the refund's link (NULL when it has none)
--   refund_link_on_hold  1 when that link does not work
--   purchase_txn_date    the linked purchase's date, also while on hold
--   refund_count         on a purchase: how many working refunds it has
--   latest_refund_date   on a purchase: the date of the last of them
--   has_no_purchase      1 when the user answered "No purchase"
--   own_...              what the row would show WITHOUT its link, for the
--                        view at the bottom of this file; the same as the plain column
--                        for a row without a working link
--
-- `category_source` is 'refund' for a working link. Nothing is stored on the rows, so
-- unlinking restores everything.
CREATE VIEW v_effective_transactions AS
-- Only the rows that are in a link, read once. The list of ids lets SQLite look up those
-- few rows instead of working out every row a second time.
WITH linked_rows AS MATERIALIZED (
    SELECT *
    FROM v_transactions_before_links
    WHERE transaction_id IN (
        SELECT refund_transaction_id FROM refund_links
        UNION
        SELECT purchase_transaction_id FROM refund_links
    )
),
-- One line per link that works, holding what the refund takes from its purchase. `IS`
-- compares like `=`, but also says that NULL is the same as NULL (a whole row).
working_links AS MATERIALIZED (
    SELECT
        link.refund_link_id,
        link.purchase_transaction_id,
        link.purchase_split_id,
        refund.txn_date AS refund_txn_date,
        purchase.txn_date,
        purchase.category,
        purchase.category_group,
        purchase.extra_categories,
        purchase.extras_source,
        purchase.paid_by,
        purchase.funded_by,
        purchase.for_whom,
        purchase.place_id,
        purchase.place_name,
        purchase.place_source,
        purchase.omit_from_map,
        purchase.flight_id,
        purchase.item_id,
        purchase.item_role,
        purchase.item_name,
        purchase.for_people
    FROM refund_links AS link
    JOIN linked_rows AS refund
        ON refund.transaction_id = link.refund_transaction_id
       AND refund.split_id IS link.refund_split_id
    JOIN linked_rows AS purchase
        ON purchase.transaction_id = link.purchase_transaction_id
       AND purchase.split_id IS link.purchase_split_id
    WHERE refund.category <> 'transfer'
      AND purchase.category <> 'transfer'
      AND refund.item_role IS NOT 'sale'
),
-- What each purchase shows about its refunds.
refunds_of_a_purchase AS MATERIALIZED (
    SELECT purchase_transaction_id, purchase_split_id,
           COUNT(*) AS refund_count, MAX(refund_txn_date) AS latest_refund_date
    FROM working_links
    GROUP BY purchase_transaction_id, purchase_split_id
)
SELECT
    own.transaction_id,
    own.split_id,
    own.piece_number,
    own.account_id,
    own.owner,
    own.txn_date,
    own.amount_cents,
    own.currency,
    own.description,
    own.source,
    -- `works.refund_link_id` is NULL for a row without a working link, so each CASE
    -- below reads "from the purchase when the link works, else the row's own".
    CASE WHEN works.refund_link_id IS NULL THEN own.category
         ELSE works.category END AS category,
    own.notes,
    CASE WHEN works.refund_link_id IS NULL THEN own.for_whom
         ELSE works.for_whom END AS for_whom,
    CASE WHEN works.refund_link_id IS NULL THEN own.paid_by
         ELSE works.paid_by END AS paid_by,
    CASE WHEN works.refund_link_id IS NULL THEN own.funded_by
         ELSE works.funded_by END AS funded_by,
    own.account_name,
    own.account_type,
    CASE WHEN works.refund_link_id IS NULL THEN own.item_id
         ELSE works.item_id END AS item_id,
    CASE WHEN works.refund_link_id IS NULL THEN own.item_role
         ELSE works.item_role END AS item_role,
    CASE WHEN works.refund_link_id IS NULL THEN own.item_name
         ELSE works.item_name END AS item_name,
    own.has_split_history,
    CASE WHEN works.refund_link_id IS NULL THEN own.money_in_kind
         ELSE 'refund' END AS money_in_kind,
    own.original_amount_cents,
    own.piece_count,
    CASE WHEN works.refund_link_id IS NULL THEN own.category_source
         ELSE 'refund' END AS category_source,
    -- Its category comes from the purchase, so no rule decided it and nothing waits.
    CASE WHEN works.refund_link_id IS NULL THEN own.rule_id END AS rule_id,
    CASE WHEN works.refund_link_id IS NULL THEN own.rule_pattern END AS rule_pattern,
    own.is_monthly,
    CASE WHEN works.refund_link_id IS NULL THEN own.needs_review
         ELSE 0 END AS needs_review,
    CASE WHEN works.refund_link_id IS NULL THEN own.review_reason END AS review_reason,
    own.transfer_pair_id,
    own.transfer_partner_id,
    own.transfer_made_by,
    own.partner_txn_date,
    own.partner_account_name,
    own.partner_owner,
    CASE WHEN works.refund_link_id IS NULL THEN own.place_id
         ELSE works.place_id END AS place_id,
    CASE WHEN works.refund_link_id IS NULL THEN own.place_name
         ELSE works.place_name END AS place_name,
    CASE WHEN works.refund_link_id IS NULL THEN own.place_source
         ELSE works.place_source END AS place_source,
    CASE WHEN works.refund_link_id IS NULL THEN own.omit_from_map
         ELSE works.omit_from_map END AS omit_from_map,
    CASE WHEN works.refund_link_id IS NULL THEN own.flight_id
         ELSE works.flight_id END AS flight_id,
    own.bank_category,
    own.claude_category,
    own.claude_note,
    own.claude_knows_merchant,
    own.claude_clue,
    own.claude_saved_at,
    own.claude_how_decided,
    CASE WHEN works.refund_link_id IS NULL THEN own.category_group
         ELSE works.category_group END AS category_group,
    CASE WHEN works.refund_link_id IS NULL THEN own.extra_categories
         ELSE works.extra_categories END AS extra_categories,
    own.matching_rule_id,
    CASE WHEN works.refund_link_id IS NULL THEN own.extras_source
         ELSE works.extras_source END AS extras_source,
    own.kind_is_default,
    CASE WHEN works.refund_link_id IS NULL THEN own.for_people
         ELSE works.for_people END AS for_people,
    COALESCE(works.txn_date, own.txn_date) AS counts_on,
    link.refund_link_id,
    CASE WHEN link.refund_link_id IS NOT NULL AND works.refund_link_id IS NULL
         THEN 1 ELSE 0 END AS refund_link_on_hold,
    (
        SELECT purchase.txn_date FROM transactions AS purchase
        WHERE purchase.transaction_id = link.purchase_transaction_id
    ) AS purchase_txn_date,
    COALESCE(refunds.refund_count, 0) AS refund_count,
    refunds.latest_refund_date,
    EXISTS (
        SELECT 1 FROM refunds_without_purchase AS none
        WHERE none.transaction_id = own.transaction_id
          AND none.split_id IS own.split_id
    ) AS has_no_purchase,
    -- What the row would show without its link.
    own.category AS own_category,
    own.category_group AS own_category_group,
    own.category_source AS own_category_source,
    own.rule_id AS own_rule_id,
    own.rule_pattern AS own_rule_pattern,
    own.needs_review AS own_needs_review,
    own.review_reason AS own_review_reason,
    own.extra_categories AS own_extra_categories,
    own.extras_source AS own_extras_source,
    own.paid_by AS own_paid_by,
    own.funded_by AS own_funded_by,
    own.for_whom AS own_for_whom,
    own.place_id AS own_place_id,
    own.place_name AS own_place_name,
    own.place_source AS own_place_source,
    own.omit_from_map AS own_omit_from_map,
    own.flight_id AS own_flight_id,
    own.item_id AS own_item_id,
    own.item_role AS own_item_role,
    own.item_name AS own_item_name
FROM v_transactions_before_links AS own
LEFT JOIN refund_links AS link
    ON link.refund_transaction_id = own.transaction_id
   AND link.refund_split_id IS own.split_id
LEFT JOIN working_links AS works ON works.refund_link_id = link.refund_link_id
LEFT JOIN refunds_of_a_purchase AS refunds
    ON refunds.purchase_transaction_id = own.transaction_id
   AND refunds.purchase_split_id IS own.split_id;

-- The same rows, counted the other way: each linked refund WHEN IT ARRIVED.
--
-- Overview has a switch for this. The view above moves a linked refund to its purchase's
-- month; here it stays in its own month, with its own people, place and category. It is
-- still a refund, never income, because the link says so. So over all dates together
-- both views give the same total spending and the same income.
--
-- One exception, the category. A refund often has no useful category of its own. When it
-- is 'uncategorized' or an income category, the purchase's category, group and extra
-- categories are used, so the refund lowers the spending it belongs to.
--
-- What is an income category? One with more rows that count as income than rows that
-- count as spending. Its group cannot say so, because an income category may be in any
-- group. Working links count as refunds here, so a refund cannot turn its own category
-- into an income category.
--
-- This view reads only from the view above and has its columns up to `has_no_purchase`,
-- in the same order, so every query can read either one.
CREATE VIEW v_refunds_when_they_arrived AS
WITH income_categories AS MATERIALIZED (
    SELECT category
    FROM v_effective_transactions
    WHERE category NOT IN ('transfer', 'uncategorized')
    GROUP BY category
    -- A comparison is 1 or 0 in SQLite, so SUM counts the rows where it is true.
    HAVING SUM(COALESCE(money_in_kind, '') = 'income')
         > SUM(amount_cents < 0 OR COALESCE(money_in_kind, '') = 'refund')
),
rows AS (
    SELECT
        *,
        refund_link_id IS NOT NULL
        AND refund_link_on_hold = 0
        AND (own_category = 'uncategorized'
             OR own_category IN (SELECT category FROM income_categories)
        ) AS uses_purchase_category
    FROM v_effective_transactions
)
SELECT
    rows.transaction_id,
    rows.split_id,
    rows.piece_number,
    rows.account_id,
    rows.owner,
    rows.txn_date,
    rows.amount_cents,
    rows.currency,
    rows.description,
    rows.source,
    CASE WHEN rows.uses_purchase_category THEN rows.category
         ELSE rows.own_category END AS category,
    rows.notes,
    rows.own_for_whom AS for_whom,
    rows.own_paid_by AS paid_by,
    rows.own_funded_by AS funded_by,
    rows.account_name,
    rows.account_type,
    rows.own_item_id AS item_id,
    rows.own_item_role AS item_role,
    rows.own_item_name AS item_name,
    rows.has_split_history,
    rows.money_in_kind,
    rows.original_amount_cents,
    rows.piece_count,
    CASE WHEN rows.uses_purchase_category THEN rows.category_source
         ELSE rows.own_category_source END AS category_source,
    rows.own_rule_id AS rule_id,
    rows.own_rule_pattern AS rule_pattern,
    rows.is_monthly,
    rows.own_needs_review AS needs_review,
    rows.own_review_reason AS review_reason,
    rows.transfer_pair_id,
    rows.transfer_partner_id,
    rows.transfer_made_by,
    rows.partner_txn_date,
    rows.partner_account_name,
    rows.partner_owner,
    rows.own_place_id AS place_id,
    rows.own_place_name AS place_name,
    rows.own_place_source AS place_source,
    rows.own_omit_from_map AS omit_from_map,
    rows.own_flight_id AS flight_id,
    rows.bank_category,
    rows.claude_category,
    rows.claude_note,
    rows.claude_knows_merchant,
    rows.claude_clue,
    rows.claude_saved_at,
    rows.claude_how_decided,
    CASE WHEN rows.uses_purchase_category THEN rows.category_group
         ELSE rows.own_category_group END AS category_group,
    CASE WHEN rows.uses_purchase_category THEN rows.extra_categories
         ELSE rows.own_extra_categories END AS extra_categories,
    rows.matching_rule_id,
    CASE WHEN rows.uses_purchase_category THEN rows.extras_source
         ELSE rows.own_extras_source END AS extras_source,
    rows.kind_is_default,
    -- Not the refund's own: what was bought for one person was never the others' cost,
    -- so its refund is not theirs either, whenever it arrived.
    rows.for_people,
    rows.txn_date AS counts_on,
    rows.refund_link_id,
    rows.refund_link_on_hold,
    rows.purchase_txn_date,
    rows.refund_count,
    rows.latest_refund_date,
    rows.has_no_purchase
FROM rows;

COMMIT;
