"""Rules the Firefly jobs must agree on.

Helm ships this file in the ConfigMap of every job that imports it, next to the job's
own script, so `import firefly_common` resolves from the script's directory. Changing a
rule here changes it for every job at once, which is the point: the payee tidy and the
ledger check must call the same two names one payee, or one reports what the other was
meant to have merged.
"""
import re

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
