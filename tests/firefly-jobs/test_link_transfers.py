import pytest
from conftest import _load

lt = _load("link_transfers")

# The real shape of the case this job exists for: a standing monthly transfer that both
# banks report, with the paying bank naming the payee after the receiving IBAN.
BANK_A = "DE00100000000000000002"
BANK_B = "DE00100000000000000001"
OWN = {BANK_A: {"id": "2", "name": "Bank A Giro"},
       BANK_B: {"id": "99", "name": "Bank B Haushalt"}}

SELF_PAYEE = f"Kontoinhaber ({BANK_B})"


def group(gid, split_list):
    return {"id": gid, "attributes": {"transactions": split_list}}


def wd(amount="1350.00", date="2026-10-26", src="2", payee=SELF_PAYEE,
       journal="7354", ext="2026-10-26.0"):
    return {"transaction_journal_id": journal, "type": "withdrawal", "date": date + "T00:00:00+01:00",
            "amount": amount, "source_id": src, "source_name": "Bank A Giro",
            "destination_id": "601", "destination_name": payee,
            "description": "Haushalt Uebertrag", "external_id": ext}


def dp(amount="1350.00", date="2026-10-26", dest="99", journal="7356",
       ext="00000000000000000000000000000001"):
    return {"transaction_journal_id": journal, "type": "deposit", "date": date + "T00:00:00+01:00",
            "amount": amount, "source_id": "27", "source_name": "Kontoinhaber",
            "destination_id": dest, "destination_name": "Bank B Haushalt",
            "description": "Haushalt Uebertrag / Ueberweisung", "external_id": ext}


def canonical():
    return [group("7268", [wd()]), group("7270", [dp()])]


class TestAmounts:
    def test_cents_round_trip(self):
        assert lt.cents("1350.00") == 135000
        assert lt.cents("1350.000000000000") == 135000
        assert lt.amount(135000) == "1,350.00"

    def test_cents_does_not_drift_on_awkward_values(self):
        assert lt.cents("110.85") == 11085
        assert lt.cents("0.07") == 7


class TestIbanInPayeeName:
    def test_embedded_iban_is_found(self):
        assert lt.own_account_in(SELF_PAYEE, OWN)["id"] == "99"

    def test_spacing_and_punctuation_are_ignored(self):
        spaced = "Kontoinhaber DE00 1000 0000 0000 0000 01"
        assert lt.own_account_in(spaced, OWN)["id"] == "99"

    def test_lowercase_is_found(self):
        assert lt.own_account_in(f"zahlung an {BANK_B.lower()}", OWN)["id"] == "99"

    def test_a_foreign_iban_is_not_a_match(self):
        assert lt.own_account_in("REWE DE89370400440532013000", OWN) is None

    def test_no_name_is_not_a_match(self):
        assert lt.own_account_in(None, OWN) is None
        assert lt.own_account_in("", OWN) is None


class TestPairing:
    def test_the_canonical_pair(self):
        pairs, refusals = lt.plan(canonical(), OWN)
        assert refusals == []
        assert len(pairs) == 1
        p = pairs[0]
        assert (p["date"], p["cents"]) == ("2026-10-26", 135000)
        assert (p["source_id"], p["target_id"]) == ("2", "99")

    def test_the_receiving_half_survives(self):
        # The deposit carries the receiving bank's stable external_id; the paying side's
        # is derived from its statement position and is worthless once the row is gone.
        p = lt.plan(canonical(), OWN)[0][0]
        assert p["keep"] == "7270"
        assert p["drop"] == "7268"
        assert p["keep_split"]["external_id"] == "00000000000000000000000000000001"

    def test_source_comes_from_the_withdrawal_not_the_deposit(self):
        # The deposit's own source is a revenue account (27) and must not survive.
        p = lt.plan(canonical(), OWN)[0][0]
        assert p["source_id"] == "2"


class TestLeftAlone:
    def test_a_lone_withdrawal_is_silent(self):
        # Already reported by the nightly check; repeating it here would mail nightly.
        assert lt.plan([group("1", [wd()])], OWN) == ([], [])

    def test_a_lone_deposit_is_silent(self):
        assert lt.plan([group("1", [dp()])], OWN) == ([], [])

    def test_different_amounts_do_not_pair(self):
        assert lt.plan([group("1", [wd()]), group("2", [dp(amount="1300.00")])], OWN) == ([], [])

    def test_different_dates_do_not_pair(self):
        assert lt.plan([group("1", [wd()]), group("2", [dp(date="2026-10-27")])], OWN) == ([], [])

    def test_a_deposit_into_a_foreign_account_is_ignored(self):
        assert lt.plan([group("1", [wd()]), group("2", [dp(dest="999")])], OWN) == ([], [])

    def test_a_payee_without_an_own_iban_is_ignored(self):
        plain = group("1", [wd(payee="REWE SAGT DANKE")])
        assert lt.plan([plain, group("2", [dp()])], OWN) == ([], [])

    def test_an_existing_transfer_is_ignored(self):
        already = dict(dp()); already["type"] = "transfer"
        assert lt.plan([group("1", [wd()]), group("2", [already])], OWN) == ([], [])

    def test_a_split_transaction_is_never_touched(self):
        # Deliberate structure. Converting or deleting one is not a mechanical fix.
        assert lt.plan([group("1", [wd(), wd()]), group("2", [dp()])], OWN) == ([], [])


class TestRefusals:
    def test_two_withdrawals_for_one_deposit(self):
        pairs, refusals = lt.plan(
            [group("1", [wd(journal="a", ext="2026-10-26.0")]),
             group("2", [wd(journal="b", ext="2026-10-26.9")]),
             group("3", [dp()])], OWN)
        assert pairs == []
        assert len(refusals) == 1 and "ambiguous" in refusals[0]
        assert "'1', '2'" in refusals[0] or "1" in refusals[0]

    def test_two_deposits_for_one_withdrawal(self):
        pairs, refusals = lt.plan(
            [group("1", [wd()]),
             group("2", [dp(journal="a", ext="A")]),
             group("3", [dp(journal="b", ext="B")])], OWN)
        assert pairs == []
        assert len(refusals) == 1 and "ambiguous" in refusals[0]

    def test_payee_carrying_its_own_source_iban(self):
        # Would otherwise plan a transfer from an account to itself.
        odd = group("1", [wd(src="99")])
        pairs, refusals = lt.plan([odd, group("2", [dp()])], OWN)
        assert pairs == []
        assert len(refusals) == 1 and "own source account" in refusals[0]

    def test_an_ambiguous_day_does_not_block_a_clean_one(self):
        clean_w = wd(date="2026-09-28", journal="x", ext="2026-09-28.0")
        clean_d = dp(date="2026-09-28", journal="y", ext="GUID-SEP")
        pairs, refusals = lt.plan(
            [group("1", [wd()]), group("2", [wd(journal="b", ext="dup")]), group("3", [dp()]),
             group("4", [clean_w]), group("5", [clean_d])], OWN)
        assert len(pairs) == 1 and pairs[0]["date"] == "2026-09-28"
        assert len(refusals) == 1


class TestPayload:
    def test_converts_the_kept_journal_to_a_transfer(self):
        p = lt.plan(canonical(), OWN)[0][0]
        body = lt.transfer_payload(p)["transactions"][0]
        assert body["transaction_journal_id"] == "7356"
        assert body["type"] == "transfer"
        assert body["source_id"] == "2"
        assert body["destination_id"] == "99"

    def test_leaves_the_banks_own_wording_alone(self):
        # A job has nothing better to put in the description, and inventing a label
        # would hide what the statement said.
        body = lt.transfer_payload(lt.plan(canonical(), OWN)[0][0])["transactions"][0]
        assert "description" not in body
        assert "category_id" not in body and "category_name" not in body


class TestDedupe:
    def test_a_group_on_a_page_boundary_is_not_offered_twice(self):
        g = group("7268", [wd()])
        assert [x["id"] for x in lt.dedupe([g, g, group("7270", [dp()])])] == ["7268", "7270"]

    def test_a_duplicated_half_still_pairs_exactly_once(self):
        w, d = group("7268", [wd()]), group("7270", [dp()])
        pairs, refusals = lt.plan(lt.dedupe([w, d, w, d]), OWN)
        assert len(pairs) == 1 and refusals == []


# A broker account is the real case: its import leaves movements to and from own accounts
# out, so the broker-side half never arrives, and it holds no IBAN in Firefly at all.
BROKER_IBAN = "DE00100000000000000003"
SOLE = {BROKER_IBAN: {"id": "257", "name": "Broker"}}
BROKER_PAYEE = f"Kontoinhaber ({BROKER_IBAN})"


def wd_broker(amount="3000.00", date="2026-10-27", src="2", payee=BROKER_PAYEE, journal="7363"):
    return {"transaction_journal_id": journal, "type": "withdrawal",
            "date": date + "T00:00:00+01:00", "amount": amount,
            "source_id": src, "source_name": "Bank A Giro",
            "destination_id": "5", "destination_name": payee,
            "description": "Aktiendepot", "external_id": "2026-10-27.3"}


class TestSoleSourceHalves:
    def test_a_lone_half_is_converted(self):
        converts, refusals = lt.sole_source_halves([group("7277", [wd_broker()])], SOLE)
        assert refusals == []
        assert len(converts) == 1
        c = converts[0]
        assert (c["group"], c["source_id"], c["target_id"]) == ("7277", "2", "257")
        assert c["cents"] == 300000

    def test_without_configuration_nothing_happens(self):
        assert lt.sole_source_halves([group("7277", [wd_broker()])], {}) == ([], [])
        assert lt.sole_source_halves([group("7277", [wd_broker()])], None) == ([], [])

    def test_several_on_one_day_are_all_converted(self):
        # Two genuine transfers of the same size on the same day are not ambiguous here:
        # there is no second half to pick between, each one simply needs retyping.
        converts, refusals = lt.sole_source_halves(
            [group("1", [wd_broker(journal="a")]), group("2", [wd_broker(journal="b")])], SOLE)
        assert refusals == []
        assert sorted(c["group"] for c in converts) == ["1", "2"]

    def test_a_payee_for_another_account_is_ignored(self):
        assert lt.sole_source_halves([group("1", [wd_broker(payee=SELF_PAYEE)])], SOLE) == ([], [])

    def test_a_plain_payee_is_ignored(self):
        assert lt.sole_source_halves([group("1", [wd_broker(payee="REWE")])], SOLE) == ([], [])

    def test_transfers_and_unrelated_deposits_are_ignored(self):
        already = dict(wd_broker()); already["type"] = "transfer"
        assert lt.sole_source_halves([group("1", [already])], SOLE) == ([], [])
        assert lt.sole_source_halves([group("2", [dp()])], SOLE) == ([], [])

    def test_a_split_transaction_is_never_touched(self):
        assert lt.sole_source_halves([group("1", [wd_broker(), wd_broker()])], SOLE) == ([], [])

    def test_a_matching_deposit_blocks_the_conversion(self):
        # The other side was posted after all; which half to keep is then a decision.
        other = {"transaction_journal_id": "z", "type": "deposit",
                 "date": "2026-10-27T00:00:00+01:00", "amount": "3000.00",
                 "source_id": "27", "source_name": "Kontoinhaber",
                 "destination_id": "257", "destination_name": "Broker",
                 "description": "Incoming", "external_id": "tr-x"}
        converts, refusals = lt.sole_source_halves(
            [group("7277", [wd_broker()]), group("9", [other])], SOLE)
        assert converts == []
        assert len(refusals) == 1 and "matching deposit" in refusals[0]

    def test_a_deposit_of_another_amount_does_not_block(self):
        other = {"transaction_journal_id": "z", "type": "deposit",
                 "date": "2026-10-27T00:00:00+01:00", "amount": "99.00",
                 "source_id": "27", "source_name": "x",
                 "destination_id": "257", "destination_name": "Broker",
                 "description": "Incoming", "external_id": "tr-y"}
        converts, refusals = lt.sole_source_halves(
            [group("7277", [wd_broker()]), group("9", [other])], SOLE)
        assert len(converts) == 1 and refusals == []

    def test_payee_carrying_its_own_source_iban(self):
        converts, refusals = lt.sole_source_halves([group("1", [wd_broker(src="257")])], SOLE)
        assert converts == []
        assert len(refusals) == 1 and "own source account" in refusals[0]


def dp_broker(amount="25000.00", date="2026-01-20", dest="2", payee=BROKER_PAYEE, journal="401"):
    return {"transaction_journal_id": journal, "type": "deposit",
            "date": date + "T00:00:00+01:00", "amount": amount,
            "source_id": "78", "source_name": payee,
            "destination_id": dest, "destination_name": "Bank A Giro",
            "description": "Auszahlung", "external_id": "2026-01-20.1"}


class TestSoleSourceOutgoing:
    # The other direction: money leaving the broker for an own bank account. The bank
    # books the arrival as a deposit from a payee carrying the broker's IBAN.

    def test_a_lone_deposit_becomes_a_transfer_out_of_the_sole_account(self):
        converts, refusals = lt.sole_source_halves([group("397", [dp_broker()])], SOLE)
        assert refusals == []
        c = converts[0]
        assert (c["source_id"], c["target_id"]) == ("257", "2")
        assert (c["bank_id"], c["sole_id"], c["sole_delta"]) == ("2", "257", -2500000)

    def test_the_incoming_direction_moves_the_sole_account_up(self):
        c = lt.sole_source_halves([group("7277", [wd_broker()])], SOLE)[0][0]
        assert (c["bank_id"], c["sole_id"], c["sole_delta"]) == ("2", "257", 300000)

    def test_a_matching_withdrawal_blocks_the_conversion(self):
        other = {"transaction_journal_id": "z", "type": "withdrawal",
                 "date": "2026-01-20T00:00:00+01:00", "amount": "25000.00",
                 "source_id": "257", "source_name": "Broker",
                 "destination_id": "40", "destination_name": "Kontoinhaber",
                 "description": "Outgoing", "external_id": "tlx-x"}
        converts, refusals = lt.sole_source_halves(
            [group("397", [dp_broker()]), group("9", [other])], SOLE)
        assert converts == []
        assert len(refusals) == 1 and "matching withdrawal" in refusals[0]

    def test_payee_carrying_its_own_destination_iban(self):
        converts, refusals = lt.sole_source_halves([group("1", [dp_broker(dest="257")])], SOLE)
        assert converts == []
        assert len(refusals) == 1 and "own destination account" in refusals[0]

    def test_a_plain_deposit_is_ignored(self):
        assert lt.sole_source_halves([group("1", [dp_broker(payee="Arbeitgeber")])], SOLE) == ([], [])

    def test_payload_swaps_in_the_sole_account_as_source(self):
        c = lt.sole_source_halves([group("397", [dp_broker()])], SOLE)[0][0]
        assert lt.convert_payload(c)["transactions"][0] == {
            "transaction_journal_id": "401", "type": "transfer",
            "source_id": "257", "destination_id": "2"}


class TestConvertPayload:
    def test_retypes_only_type_and_destination(self):
        c = lt.sole_source_halves([group("7277", [wd_broker()])], SOLE)[0][0]
        body = lt.convert_payload(c)["transactions"][0]
        assert body == {"transaction_journal_id": "7363", "type": "transfer",
                        "source_id": "2", "destination_id": "257"}

    def test_leaves_description_category_and_external_id_alone(self):
        # The bank's external_id is what its own import recognises the row by on the
        # next fetch, so it must survive untouched or the row is imported again.
        body = lt.convert_payload(
            lt.sole_source_halves([group("7277", [wd_broker()])], SOLE)[0][0])["transactions"][0]
        for f in ("description", "category_id", "category_name", "external_id"):
            assert f not in body


class TestJoinAndConvertDoNotOverlap:
    def test_the_pairing_pass_ignores_a_sole_source_payee(self):
        # 257 holds no IBAN in Firefly, so it never enters the ledger-read map and the
        # join path cannot see it. The two passes therefore cannot both claim a row.
        assert lt.plan([group("7277", [wd_broker()])], OWN) == ([], [])

    def test_the_conversion_pass_ignores_a_joinable_pair(self):
        assert lt.sole_source_halves(canonical(), SOLE) == ([], [])


# A movement whose receiving side was already booked as a transfer by one import (the
# importer matched the IBAN to an own account) while the other bank's import booked its
# own half as a plain deposit or withdrawal. The transfer is complete; the half is a
# duplicate of it.
GIRO_T = "DE00100000000000000003"
OWN3 = dict(OWN, **{GIRO_T: {"id": "1050", "name": "Bank C Giro"}})


def tr(amount="550.00", date="2026-12-01", src="1050", dst="99", journal="9900",
       desc="Haushaltskonto"):
    return {"transaction_journal_id": journal, "type": "transfer", "date": date + "T00:00:00+01:00",
            "amount": amount, "source_id": src, "source_name": "Bank C Giro",
            "destination_id": dst, "destination_name": "Bank B Haushalt",
            "description": desc, "external_id": ""}


def dp_half(amount="550.00", date="2026-12-02", dest="99", journal="9901",
            desc="Haushaltskonto", payee="Kontoinhaberin"):
    return {"transaction_journal_id": journal, "type": "deposit", "date": date + "T00:00:00+01:00",
            "amount": amount, "source_id": "111", "source_name": payee,
            "destination_id": dest, "destination_name": "Bank B Haushalt",
            "description": desc, "external_id": "cdh-1"}


def wd_half(amount="550.00", date="2026-11-30", src="1050", journal="9902",
            desc="Haushaltskonto", payee=SELF_PAYEE):
    return {"transaction_journal_id": journal, "type": "withdrawal", "date": date + "T00:00:00+01:00",
            "amount": amount, "source_id": src, "source_name": "Bank C Giro",
            "destination_id": "601", "destination_name": payee,
            "description": desc, "external_id": "x-1"}


class TestTransferredHalves:
    def test_the_receiving_banks_deposit_is_dropped(self):
        drops, refusals = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half()])], OWN3)
        assert refusals == []
        assert [(d["group"], d["account_id"], d["delta"]) for d in drops] == [("d1", "99", -55000)]
        assert drops[0]["transfer_group"] == "t1"

    def test_the_paying_banks_withdrawal_is_dropped(self):
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("w1", [wd_half()])], OWN3)
        assert [(d["group"], d["account_id"], d["delta"]) for d in drops] == [("w1", "1050", 55000)]

    def test_a_few_days_apart_still_match(self):
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half(date="2026-12-04")])], OWN3)
        assert len(drops) == 1

    def test_a_week_apart_does_not_match(self):
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half(date="2026-12-09")])], OWN3)
        assert drops == []

    def test_another_amount_does_not_match(self):
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half(amount="551.00")])], OWN3)
        assert drops == []

    def test_another_purpose_does_not_match(self):
        # Same amount, same days, but a different payment - rent rather than housekeeping.
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half(desc="Miete Dezember")])], OWN3)
        assert drops == []

    def test_purpose_may_be_extended_by_the_other_bank(self):
        drops, _ = lt.transferred_halves(
            [group("t1", [tr()]), group("d1", [dp_half(desc="Haushaltskonto Uebertrag / Ueberweisung")])], OWN3)
        assert len(drops) == 1

    def test_bank_fields_appended_to_the_purpose_are_ignored(self):
        # The paying bank appends the TAN method and the payee's IBAN and BIC; the
        # receiving bank appends its own words. Neither text contains the other until
        # the bank fields are gone.
        groups = [group("t1", [tr(desc="Steuer 2025 SecureGo plus IBAN: DE00 1234 5678 9000 0000 00 "
                                       "BIC: TESTDEFFXXX")]),
                  group("d1", [dp_half(desc="Steuer 2025 Uebertrag / Ueberweisung - Echtzeit")])]
        drops, _ = lt.transferred_halves(groups, OWN3)
        assert len(drops) == 1

    def test_bank_fields_alone_do_not_make_a_match(self):
        groups = [group("t1", [tr(desc="Miete SecureGo plus IBAN: DE00 1234 5678 9000 0000 00 BIC: TESTDEFFXXX")]),
                  group("d1", [dp_half(desc="Steuer 2025 Uebertrag IBAN: DE00 1234 5678 9000 0000 00")])]
        drops, _ = lt.transferred_halves(groups, OWN3)
        assert drops == []

    @pytest.mark.parametrize("theirs", ["Chrodegang Strase", "Chrodegang Strasse", "CHRODEGANG STRASSE"])
    def test_banks_spell_sharp_s_differently(self, theirs):
        groups = [group("t1", [tr(desc="Chrodegang Stra\u00dfe")]), group("d1", [dp_half(desc=theirs)])]
        drops, _ = lt.transferred_halves(groups, OWN3)
        assert len(drops) == 1

    def test_umlauts_spelled_out_match(self):
        groups = [group("t1", [tr(desc="Geb\u00fchr K\u00fcche")]), group("d1", [dp_half(desc="Gebuehr Kueche")])]
        assert len(lt.transferred_halves(groups, OWN3)[0]) == 1

    def test_a_deposit_into_another_account_is_ignored(self):
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half(dest="235")])], OWN3)
        assert drops == []

    def test_a_transfer_to_a_foreign_account_is_ignored(self):
        drops, _ = lt.transferred_halves([group("t1", [tr(dst="777")]), group("d1", [dp_half(dest="777")])], OWN3)
        assert drops == []

    def test_each_half_is_used_once(self):
        groups = [group("t1", [tr()]), group("t2", [tr(journal="9910", date="2026-12-02")]),
                  group("d1", [dp_half()])]
        drops, refusals = lt.transferred_halves(groups, OWN3)
        assert len(drops) == 1

    def test_two_candidates_are_refused(self):
        groups = [group("t1", [tr()]), group("d1", [dp_half()]), group("d2", [dp_half(journal="9905")])]
        drops, refusals = lt.transferred_halves(groups, OWN3)
        assert drops == []
        assert len(refusals) == 1 and "t1" in refusals[0]

    def test_a_split_transaction_is_never_touched(self):
        drops, _ = lt.transferred_halves([group("t1", [tr()]), group("d1", [dp_half(), dp_half(journal="9906")])], OWN3)
        assert drops == []

    def test_a_deposit_with_its_own_paying_half_is_left_to_the_pairing(self):
        # Both partners pay the same amount into the shared account on the same day. The
        # other partner's deposit has a self-payee withdrawal of its own and is joined by
        # the ordinary pairing; only the deposit without one is the duplicate.
        groups = [group("t1", [tr(date="2026-12-01")]),
                  group("d1", [dp_half(date="2026-12-01", payee="Kontoinhaberin")]),
                  group("d2", [dp_half(date="2026-12-01", payee="Kontoinhaber", journal="9907")]),
                  group("w2", [wd(amount="550.00", date="2026-12-01", journal="9908")])]
        drops, refusals = lt.transferred_halves(groups, OWN3)
        assert refusals == []
        assert [d["group"] for d in drops] == ["d1"]
        pairs, pair_refusals = lt.plan([g for g in groups if g["id"] != "d1"], OWN3)
        assert pair_refusals == [] and [(p["keep"], p["drop"]) for p in pairs] == [("d2", "w2")]


class TestMailSubject:
    # A fix that worked needs no one; only what is left to do, or a dry run someone
    # asked to see, is worth a mail.
    def test_a_night_of_successful_fixes_sends_nothing(self):
        assert lt.mail_subject(done=["joined x"], refusals=[], dry_run=False) is None

    def test_a_refusal_is_mailed(self):
        assert lt.mail_subject(["joined x"], ["y"], False) == \
            "Firefly transfer join: 1 fixed, 1 needing attention"

    def test_a_dry_run_is_mailed(self):
        assert lt.mail_subject(["joined x"], [], True) == "Firefly transfer join: 1 dry-run"

    def test_nothing_to_do_sends_nothing(self):
        assert lt.mail_subject([], [], False) is None

