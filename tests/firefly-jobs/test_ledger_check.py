from conftest import _load

lc = _load("ledger_check")

OWN = {"DE00100000000000000001": "Bank B Haushalt",
       "DE00100000000000000003": "Broker"}
LOAN_PAYEES = {"49", "50", "244"}


def split(**kw):
    base = {"type": "withdrawal", "date": "2026-10-05T00:00:00+02:00", "amount": "100.00",
            "source_id": "2", "source_name": "Bank A Giro", "destination_id": "900",
            "destination_name": "Some Shop", "description": "x",
            "category_name": "Shopping/Online", "external_id": "e1"}
    base.update(kw)
    return base


def grp(gid, *s):
    return {"id": gid, "attributes": {"transactions": list(s)}}


class TestDedupe:
    def test_repeated_group_counted_once(self):
        g = grp("1", split())
        assert len(lc.dedupe([g, g, g])) == 1

    def test_distinct_groups_kept(self):
        assert len(lc.dedupe([grp("1", split()), grp("2", split())])) == 2


class TestUnlinkedTransfers:
    def test_payee_name_carrying_an_own_iban(self):
        hits = lc.unlinked_transfers(
            [grp("10", split(destination_name="Kontoinhaber (DE00100000000000000001)",
                             amount="1350.00"))], OWN, LOAN_PAYEES)
        assert len(hits) == 1
        assert "Bank B Haushalt" in hits[0]

    def test_known_loan_payee_without_an_iban(self):
        # Every loan account has no IBAN in Firefly, so the name signature cannot
        # work and the payee id is the only handle.
        hits = lc.unlinked_transfers(
            [grp("11", split(destination_id="244", destination_name="Kontoinhaber Partnerin"))],
            OWN, LOAN_PAYEES)
        assert len(hits) == 1 and "payee #244" in hits[0]

    def test_real_transfers_are_not_flagged(self):
        # An already-correct transfer must never be reported, or the job mails forever.
        hits = lc.unlinked_transfers(
            [grp("12", split(type="transfer", destination_id="99",
                             destination_name="Bank B Haushalt"))], OWN, LOAN_PAYEES)
        assert hits == []

    def test_a_half_too_young_to_have_been_joined_is_not_reported_yet(self):
        # The other bank often books its side a day later; the nightly transfer join
        # pairs the halves then, so a fresh half is no news yet.
        rows = [grp("15", split(destination_name="Kontoinhaber (DE00100000000000000001)",
                                date="2026-10-05T00:00:00+02:00"))]
        assert lc.unlinked_transfers(rows, OWN, LOAN_PAYEES, settled_by="2026-10-04") == []
        assert len(lc.unlinked_transfers(rows, OWN, LOAN_PAYEES, settled_by="2026-10-05")) == 1

    def test_ordinary_expense_is_not_flagged(self):
        assert lc.unlinked_transfers([grp("13", split())], OWN, LOAN_PAYEES) == []

    def test_each_group_reported_once_even_if_both_sides_match(self):
        hits = lc.unlinked_transfers(
            [grp("14", split(source_name="Kontoinhaber (DE00100000000000000003)",
                             destination_name="Kontoinhaber (DE00100000000000000001)",
                             type="deposit"))], OWN, LOAN_PAYEES)
        assert len(hits) == 1


class TestDuplicates:
    def test_same_external_id_and_identical_row(self):
        s = split(external_id="ABC")
        definite, review = lc.duplicates([grp("20", s), grp("21", dict(s))])
        assert len(definite) == 1 and "ABC" in definite[0]
        assert review == 0

    def test_identical_rows_with_different_external_ids_are_review_only(self):
        # Four identical small card payments in one day are real; listing them would
        # mail noise every night, so they are counted and not named.
        definite, review = lc.duplicates(
            [grp("22", split(external_id="A")), grp("23", split(external_id="B"))])
        assert definite == []
        assert review == 1

    def test_distinct_transactions_are_clean(self):
        definite, review = lc.duplicates(
            [grp("24", split(external_id="A", amount="1.00")),
             grp("25", split(external_id="B", amount="2.00"))])
        assert (definite, review) == ([], 0)

    def test_missing_external_ids_never_count_as_definite(self):
        definite, _ = lc.duplicates(
            [grp("26", split(external_id="")), grp("27", split(external_id=None))])
        assert definite == []

    def test_identical_rows_without_external_ids_are_counted_for_review(self):
        # Banks imported from CSV or FinTS carry no external_id, so a row booked twice
        # there has nothing but its content to give it away.
        _, review = lc.duplicates(
            [grp("28", split(external_id="")), grp("29", split(external_id=None))])
        assert review == 1

    def test_same_row_on_two_different_accounts_is_not_a_duplicate(self):
        # Two people get the same interest from the same broker on the same day.
        _, review = lc.duplicates(
            [grp("30", split(type="deposit", source_id="800", source_name="INTEREST_PAYMENT",
                             destination_id="2", external_id="A")),
             grp("31", split(type="deposit", source_id="800", source_name="INTEREST_PAYMENT",
                             destination_id="3", external_id="B"))])
        assert review == 0


class TestUncategorised:
    def test_lists_only_uncategorised_non_transfers(self):
        rows = lc.uncategorised([
            grp("30", split(category_name=None, destination_name="Edmund", amount="500.00")),
            grp("31", split(category_name="Lebensmittel")),
            # an own-account move legitimately has no category
            grp("32", split(type="transfer", category_name=None)),
        ])
        assert len(rows) == 1 and "Edmund" in rows[0]

    def test_counterparties_aggregate_and_sort_by_value(self):
        rows = lc.uncategorised([
            grp("33", split(category_name=None, destination_name="Small", amount="5.00")),
            grp("34", split(category_name=None, destination_name="Big", amount="900.00")),
            grp("35", split(category_name=None, destination_name="Big", amount="100.00")),
        ])
        assert "Big" in rows[0] and "1,000.00" in rows[0]
        assert "2x" in rows[0].replace(" ", "") or "2x" in rows[0]

    def test_clean_ledger_returns_nothing(self):
        assert lc.uncategorised([grp("36", split())]) == []


class TestDuplicatePayees:
    def test_iban_suffixed_twin(self):
        rows = lc.duplicate_payees([
            ("241", "revenue", "Mieterin Beispiel"),
            ("1013", "revenue", "Mieterin Beispiel (DE00100000000000000004)")])
        assert len(rows) == 1 and "#241" in rows[0] and "#1013" in rows[0]

    def test_case_only_twin(self):
        # Hetzner really exists twice this way; `contains` rules hide it, reports should not.
        rows = lc.duplicate_payees([
            ("1", "expense", "Hetzner Online GmbH"),
            ("2", "expense", "HETZNER ONLINE GMBH")])
        assert len(rows) == 1

    def test_revenue_and_expense_pair_is_not_a_duplicate(self):
        # Firefly keeps the two namespaces apart; one of each is correct for anyone you
        # both pay and receive from. Flagging these would mail noise forever.
        assert lc.duplicate_payees([
            ("61", "revenue", "MIETER BEISPIEL"),
            ("571", "expense", "Mieter Beispiel")]) == []

    def test_umlaut_spellings_are_one_payee(self):
        # Card terminals drop the umlaut, broker exports transliterate it, other sources
        # keep it - three spellings of one shop, and Firefly makes each its own payee.
        rows = lc.duplicate_payees([
            ("1", "expense", "Br\u00e4ustube Beispiel"),
            ("2", "expense", "Braeustube Beispiel"),
            ("3", "expense", "BRAUSTUBE BEISPIEL")])
        assert len(rows) == 1 and rows[0].count("#") == 3

    def test_eszett_and_ss_are_one_payee(self):
        rows = lc.duplicate_payees([
            ("1", "expense", "Gro\u00dfmarkt Beispiel"),
            ("2", "expense", "GROSSMARKT BEISPIEL")])
        assert len(rows) == 1

    def test_distinct_payees_are_clean(self):
        assert lc.duplicate_payees([
            ("1", "expense", "Supermarkt Nord"),
            ("2", "expense", "Discounter Sued")]) == []

    def test_three_way_group_reported_once(self):
        rows = lc.duplicate_payees([
            ("1", "expense", "Kontoinhaber"),
            ("2", "expense", "Kontoinhaber (DE00100000000000000001)"),
            ("3", "expense", "Kontoinhaber (DE00100000000000000005)")])
        assert len(rows) == 1 and rows[0].count("#") == 3

    def test_whitespace_and_punctuation_only_twin(self):
        rows = lc.duplicate_payees([
            ("1", "expense", "Vodafone West GmbH"),
            ("2", "expense", "VodafoneWestGmbH")])
        assert len(rows) == 1

    def test_self_payees_of_own_accounts_are_not_reported(self):
        # The importer names a payee after an own account's IBAN, one per account. They
        # are what the unlinked-transfer scan matches on, so they are kept on purpose.
        payees = [("4", "expense", "Kontoinhaber"),
                  ("50", "expense", "Kontoinhaber (DE00100000000000000006)")]
        assert lc.duplicate_payees(payees) != []
        assert lc.duplicate_payees(payees, own_ibans={"DE00100000000000000006"}) == []

    def test_a_new_self_payee_needs_no_configuration(self):
        payees = [("4", "expense", "Kontoinhaber"),
                  ("50", "expense", "Kontoinhaber (DE00100000000000000006)"),
                  ("999", "expense", "Kontoinhaber (DE00100000000000000008)")]
        own = {"DE00100000000000000006", "DE00100000000000000008"}
        assert lc.duplicate_payees(payees, own_ibans=own) == []

    def test_ignored_ids_are_not_reported(self):
        payees = [("1", "expense", "Dritter Inhaber"),
                  ("141", "expense", "Dritter Inhaber (DE00100000000000000007)")]
        assert lc.duplicate_payees(payees, ignore_ids={"1", "141"}) == []

    def test_ignoring_some_does_not_hide_others(self):
        payees = [("1", "expense", "Dritter Inhaber"),
                  ("141", "expense", "Dritter Inhaber (DE00100000000000000007)"),
                  ("1035", "expense", "HETZNER ONLINE GMBH"),
                  ("279", "expense", "Hetzner Online GmbH")]
        rows = lc.duplicate_payees(payees, ignore_ids={"1", "141"})
        assert len(rows) == 1 and "etzner" in rows[0].lower()


class TestDuplicatePayeesWithBookings:
    PAYEES = [("1", "expense", "Imbiss Nord"), ("2", "expense", "IMBISS NORD")]

    def test_an_empty_second_spelling_is_not_reported(self):
        # The payee tidy moves bookings off a second spelling and leaves the empty account;
        # an empty account splits nothing.
        assert lc.duplicate_payees(self.PAYEES, has_bookings=lambda pid: pid == "1") == []

    def test_two_spellings_with_bookings_are_reported(self):
        assert len(lc.duplicate_payees(self.PAYEES, has_bookings=lambda pid: True)) == 1

