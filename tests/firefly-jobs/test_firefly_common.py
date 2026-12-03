from conftest import _load

fc = _load("firefly_common")

# Invented account data; the IBANs follow the DE00 test pattern used across these tests.
OWN = "DE00100000000000000001"


def account(name, iban=None, number=None):
    return {"attributes": {"name": name, "iban": iban, "account_number": number}}


class TestPayeeKey:
    def test_case_spacing_and_punctuation_do_not_matter(self):
        assert fc.payee_key("Imbiss Nord GmbH") == fc.payee_key("IMBISSNORD-GMBH")

    def test_umlauts_fold_with_their_transcriptions(self):
        assert fc.payee_key("B\u00e4ckerei M\u00fcller") == fc.payee_key("BAECKEREI MUELLER")

    def test_an_iban_in_brackets_after_the_name_does_not_matter(self):
        assert fc.payee_key("Stadtwerke Nord (DE00100000000000000099)") == fc.payee_key("Stadtwerke Nord")


class TestOwnIbans:
    def test_both_the_iban_and_the_account_number_field_are_read(self):
        own = fc.own_ibans([account("Giro", iban="DE00 1000 0000 0000 0000 01"),
                            account("Depot", number="DE00100000000000000002"),
                            account("Bar")])
        assert own == {OWN: "Giro", "DE00100000000000000002": "Depot"}

    def test_a_plain_account_number_is_not_an_iban(self):
        assert fc.own_ibans([account("Bausparen", number="0123456789")]) == {}

    def test_a_payee_named_after_an_own_iban_is_recognised(self):
        assert fc.carries_own_iban(f"Kontoinhaber ({OWN})", {OWN: "Giro"})
        assert not fc.carries_own_iban("Stadtwerke Nord (DE00100000000000000099)", {OWN: "Giro"})
