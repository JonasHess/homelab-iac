"""Rules the Firefly jobs must agree on.

Helm ships this file in the ConfigMap of every job that imports it, next to the job's
own script, so `import firefly_common` resolves from the script's directory. Changing a
rule here changes it for every job at once, which is the point: the payee tidy and the
ledger check must call the same two names one payee, or one reports what the other was
meant to have merged.

None of this reads the environment at import: the tests import every job with no
environment set.
"""
import json, os, re, smtplib, ssl, urllib.parse, urllib.request
from email.message import EmailMessage

IBAN = re.compile(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}")

# Some importers name a payee "Name (IBAN)". The same counterparty then sits next to a
# plain "Name" from another source, so the bracketed IBAN is not part of its identity.
IBAN_SUFFIX = re.compile(r"\s*\((?:[A-Z]{2}\d{10,30})\)\s*$")

# Umlauts reach Firefly in three spellings depending on the source - kept, transliterated
# (ae) or dropped (a) - so all three fold to the plain vowel. This can merge two genuinely
# different names that differ only there; that costs one false pair, while missing the
# fold lets a payee split unnoticed.
UMLAUTS = str.maketrans({"\u00e4": "a", "\u00f6": "o", "\u00fc": "u", "\u00df": "ss"})


def compact(text):
    """Upper-case letters and digits only - how IBANs are compared, whatever the spacing."""
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def payee_key(name):
    """Names with the same key belong to one payee.

    Case, spacing, punctuation, umlaut spelling and a bracketed IBAN after the name are
    ignored. The key is empty for a name made of nothing but those.
    """
    key = re.sub(r"[^a-z0-9]", "", IBAN_SUFFIX.sub("", name or "").lower().translate(UMLAUTS))
    return key.replace("ae", "a").replace("oe", "o").replace("ue", "u")


def own_ibans(accounts):
    """IBAN -> account name for Firefly asset and liability accounts, i.e. your own.

    Firefly holds one IBAN per account, so an account's other IBAN - the one before a bank
    merger, or one the IBAN field cannot take because the bank never reports it - goes
    into the account number field, which is read too. Values that are no IBAN (a plain
    account number) are skipped.
    """
    own = {}
    for a in accounts:
        for field in ("iban", "account_number"):
            value = compact(a["attributes"].get(field))
            if IBAN.fullmatch(value):
                own[value] = a["attributes"].get("name")
    return own


def carries_own_iban(name, own):
    """Whether a payee is named after one of your own accounts (a self-payee).

    Importers create one such payee per own account, "Holder (IBAN)", and those differ
    only in the IBAN - so they must never be treated as one payee.
    """
    digits = compact(name)
    return any(iban in digits for iban in own)


def cents(s):
    """API-formatted amount ("1234.56") to integer cents.

    Amounts are compared in integer cents wherever two of them must be exactly equal;
    float equality cannot carry that.
    """
    return int(round(float(s) * 100))


def dedupe(groups):
    """Drop repeated groups, keeping the first of each id in order.

    The paginated transaction listing returns a group sitting on a page boundary on two
    consecutive pages, so anything read with fetch_all() would otherwise count it twice.
    """
    seen, out = set(), []
    for g in groups:
        if g["id"] in seen:
            continue
        seen.add(g["id"])
        out.append(g)
    return out


# Long enough for the largest listing page (500 transactions with their splits) on a
# busy instance. A request that hangs past it fails the job, and the CronJob's deadline
# still bounds the run as a whole.
API_TIMEOUT = 120


def api(path, method="GET", body=None, params=None):
    """Call the Firefly III API and return the decoded JSON, or None for an empty answer.

    path may already carry a query string; params are added to it. body, when given, is
    sent as JSON. HTTP errors are raised as urllib.error.HTTPError for the caller to
    handle - a write that fails must not look like one that succeeded.
    """
    url = os.environ["FIREFLY_III_URL"].rstrip("/") + path
    if params:
        url += ("&" if "?" in path else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + os.environ["FIREFLY_III_ACCESS_TOKEN"],
                 "Accept": "application/json", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=API_TIMEOUT) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def fetch_all(path, params=None):
    """The data of every page of a paginated listing, in order.

    Pages are read until the pagination says there are no more. An empty listing reports
    zero pages; its first page is still the only one read. A group on a page boundary can
    appear twice - see dedupe().
    """
    out, page = [], 1
    while True:
        d = api(path, params={**(params or {}), "page": page})
        out.extend(d["data"])
        if page >= max(1, d["meta"]["pagination"]["total_pages"]):
            return out
        page += 1


def new_message(subject, body):
    """A plain-text mail addressed with the MAIL_* settings every job is given."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{os.environ.get('MAIL_FROM_NAME','Firefly')} <{os.environ['MAIL_FROM_ADDRESS']}>"
    msg["To"] = os.environ["MAIL_DESTINATION"]
    msg.set_content(body)
    return msg


def send_message(msg):
    """Send a prepared mail, attachments and all, through the MAIL_* server.

    STARTTLS verifies the server certificate unless MAIL_ENCRYPTION is set to anything
    but "tls". Failures raise; a job that has to report something should not end quietly
    when the report cannot go out.
    """
    with smtplib.SMTP(os.environ["MAIL_HOST"], int(os.environ.get("MAIL_PORT", "587")), timeout=30) as sm:
        if os.environ.get("MAIL_ENCRYPTION", "tls") == "tls":
            sm.starttls(context=ssl.create_default_context())
        sm.login(os.environ["MAIL_USERNAME"], os.environ["MAIL_PASSWORD"])
        sm.send_message(msg)


def send_mail(subject, body):
    """Send a plain-text mail; see send_message()."""
    send_message(new_message(subject, body))


def report(subject, body):
    """Mail the report, or say in the job log that no mail server is configured.

    Without MAIL_HOST a job still runs and prints its findings - that is how it is run by
    hand - so a missing mail server is logged, not an error.
    """
    if not os.environ.get("MAIL_HOST"):
        print("no MAIL_HOST configured - not mailing")
    else:
        send_mail(subject, body)
        print("mail sent")
