import json, ssl

import pytest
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


class TestCentsAndDedupe:
    def test_api_amounts_become_integer_cents(self):
        assert fc.cents("1350.000000000000") == 135000
        assert fc.cents("0.07") == 7

    def test_a_group_listed_on_two_pages_is_kept_once(self):
        g = {"id": "7", "attributes": {"transactions": []}}
        h = {"id": "8", "attributes": {"transactions": []}}
        assert [x["id"] for x in fc.dedupe([g, h, g])] == ["7", "8"]


class FakeResponse:
    def __init__(self, raw):
        self.raw = raw

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestApi:
    def serve(self, monkeypatch, raw=b'{"data": []}'):
        """Answer every request with raw and record what was asked."""
        monkeypatch.setenv("FIREFLY_III_URL", "http://firefly.example/")
        monkeypatch.setenv("FIREFLY_III_ACCESS_TOKEN", "test-token")
        seen = []

        def urlopen(req, timeout=None):
            seen.append((req, timeout))
            return FakeResponse(raw)
        monkeypatch.setattr(fc.urllib.request, "urlopen", urlopen)
        return seen

    def test_get_goes_to_the_configured_instance_with_the_token(self, monkeypatch):
        seen = self.serve(monkeypatch)
        assert fc.api("/api/v1/accounts?type=asset") == {"data": []}
        req, timeout = seen[0]
        assert req.full_url == "http://firefly.example/api/v1/accounts?type=asset"
        assert req.get_method() == "GET"
        assert req.data is None
        assert req.get_header("Authorization") == "Bearer test-token"
        assert req.get_header("Accept") == "application/json"
        assert timeout

    def test_a_body_is_sent_as_json(self, monkeypatch):
        seen = self.serve(monkeypatch)
        fc.api("/api/v1/transactions/5", "PUT", {"transactions": [{"type": "transfer"}]})
        req, _ = seen[0]
        assert req.get_method() == "PUT"
        assert json.loads(req.data) == {"transactions": [{"type": "transfer"}]}
        assert req.get_header("Content-type") == "application/json"

    def test_params_are_encoded_into_the_query(self, monkeypatch):
        seen = self.serve(monkeypatch)
        fc.api("/api/v1/accounts/7/transactions", params={"start": "2026-10-01", "page": 2})
        assert seen[0][0].full_url == ("http://firefly.example/api/v1/accounts/7/transactions"
                                       "?start=2026-10-01&page=2")

    def test_params_extend_a_query_already_in_the_path(self, monkeypatch):
        seen = self.serve(monkeypatch)
        fc.api("/api/v1/transactions?type=withdrawal", params={"page": 3})
        assert seen[0][0].full_url == "http://firefly.example/api/v1/transactions?type=withdrawal&page=3"

    def test_an_empty_answer_is_none(self, monkeypatch):
        self.serve(monkeypatch, raw=b"")
        assert fc.api("/api/v1/transactions/5", "DELETE") is None


class TestFetchAll:
    def pages(self, monkeypatch, total_pages, per_page):
        calls = []

        def api(path, params=None):
            calls.append((path, dict(params)))
            page = params["page"]
            return {"data": per_page.get(page, []),
                    "meta": {"pagination": {"total_pages": total_pages}}}
        monkeypatch.setattr(fc, "api", api)
        return calls

    def test_every_page_is_read_and_joined(self, monkeypatch):
        calls = self.pages(monkeypatch, 3, {1: ["a"], 2: ["b", "c"], 3: ["d"]})
        assert fc.fetch_all("/api/v1/transactions?limit=500") == ["a", "b", "c", "d"]
        assert [p["page"] for _, p in calls] == [1, 2, 3]

    def test_given_params_go_with_every_page(self, monkeypatch):
        calls = self.pages(monkeypatch, 2, {1: ["a"], 2: ["b"]})
        fc.fetch_all("/api/v1/accounts/7/transactions", params={"limit": 500, "start": "2026-10-01"})
        assert calls == [("/api/v1/accounts/7/transactions", {"limit": 500, "start": "2026-10-01", "page": 1}),
                         ("/api/v1/accounts/7/transactions", {"limit": 500, "start": "2026-10-01", "page": 2})]

    def test_an_empty_listing_reports_zero_pages_and_ends_after_one(self, monkeypatch):
        calls = self.pages(monkeypatch, 0, {})
        assert fc.fetch_all("/api/v1/transactions") == []
        assert len(calls) == 1


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.tls = None
        self.login_as = None

    def starttls(self, context=None):
        self.tls = context

    def login(self, user, password):
        self.login_as = user

    def send_message(self, msg):
        FakeSMTP.sent.append((self, msg))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(fc.smtplib, "SMTP", FakeSMTP)
    for k, v in {"MAIL_HOST": "mail.example", "MAIL_FROM_ADDRESS": "jobs@example.org",
                 "MAIL_DESTINATION": "owner@example.org", "MAIL_USERNAME": "jobs",
                 "MAIL_PASSWORD": "secret"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MAIL_PORT", raising=False)
    monkeypatch.delenv("MAIL_FROM_NAME", raising=False)
    monkeypatch.delenv("MAIL_ENCRYPTION", raising=False)
    return FakeSMTP.sent


class TestSendMail:
    def test_a_plain_text_mail_goes_out_over_verified_tls(self, smtp):
        fc.send_mail("Firefly check: 1 open", "line one\n")
        conn, msg = smtp[0]
        assert (conn.host, conn.port, conn.timeout) == ("mail.example", 587, 30)
        assert isinstance(conn.tls, ssl.SSLContext) and conn.tls.verify_mode == ssl.CERT_REQUIRED
        assert conn.login_as == "jobs"
        assert msg["Subject"] == "Firefly check: 1 open"
        assert msg["From"] == "Firefly <jobs@example.org>"
        assert msg["To"] == "owner@example.org"
        assert msg.get_content() == "line one\n"

    def test_tls_can_be_switched_off(self, smtp, monkeypatch):
        monkeypatch.setenv("MAIL_ENCRYPTION", "none")
        monkeypatch.setenv("MAIL_PORT", "25")
        fc.send_mail("s", "b")
        conn, _ = smtp[0]
        assert conn.port == 25 and conn.tls is None

    def test_a_prepared_message_keeps_its_attachments_and_tls(self, smtp):
        msg = fc.new_message("Firefly digest", "body\n")
        msg.add_attachment(b"{}", maintype="application", subtype="json", filename="reset.json")
        fc.send_message(msg)
        conn, sent = smtp[0]
        assert isinstance(conn.tls, ssl.SSLContext) and conn.tls.verify_mode == ssl.CERT_REQUIRED
        assert [a.get_filename() for a in sent.iter_attachments()] == ["reset.json"]
        assert sent["To"] == "owner@example.org"


class TestReport:
    def test_without_a_mail_host_it_only_says_so(self, smtp, monkeypatch, capsys):
        monkeypatch.delenv("MAIL_HOST")
        fc.report("s", "b")
        assert smtp == []
        assert capsys.readouterr().out == "no MAIL_HOST configured - not mailing\n"

    def test_with_a_mail_host_it_mails_and_says_so(self, smtp, capsys):
        fc.report("s", "b")
        assert len(smtp) == 1
        assert capsys.readouterr().out == "mail sent\n"
