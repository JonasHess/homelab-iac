import datetime, json, os, re, sys, urllib.error

from firefly_common import (IBAN_SUFFIX, api, carries_own_iban, fetch_all,
                            own_ibans as read_own_ibans, payee_key)

# Keeps one payee per merchant on withdrawals. Two things split a merchant otherwise:
#
# - A PayPal payment reaches Firefly as a withdrawal to "PayPal Europe ...", which hides
#   where the money actually went. The bank's description names the merchant, so that
#   merchant becomes the payee. Payments to private people carry no merchant - PayPal
#   leaves the name out - and stay with PayPal.
# - Firefly matches payee names exactly, and banks spell one merchant differently (one
#   upper-cases card payments, another does not), so each spelling opens its own payee.
#   Payments on a second spelling are moved onto the most readable one.
#
# - A card payment at a merchant whose terminal a payment provider runs can reach Firefly
#   as a withdrawal to that provider ("Adyen N.V.", "DZ BANK AG", ...), because the bank
#   names whoever settles the payment. The merchant stands at the start of the
#   description, so it becomes the payee, like PayPal's.
#
# Only the payee changes. The update runs without the rule engine, so categories a person
# or a rule has set stay as they are. Emptied payee accounts are left in place: removing
# accounts is not a job for an unattended run, and an empty one does no harm.

PAYPAL = re.compile(r"(?i)paypal")
MARK = "\x1f"  # stands for a bank line break ("; ") while a description is parsed
LINE = 35  # width of a SEPA remittance line, at which banks cut the description


def _phrase(text):
    """Regex for `text` that tolerates a line break between any two characters."""
    return (MARK + "?").join(re.escape(c) for c in text)


IHR = _phrase("Ihr Einkauf bei ")
FIRST = re.compile(r"\d{10,}/(?:PP\.\d+\.PP/)?\.\s*(.*?),\s*" + _phrase("Ihr"), re.I)
SECOND = re.compile(IHR + r"(.*?)(?:" + MARK + r"?\s?Lastschrift|\sEREF:|\sSVWZ\+|$)", re.I)
CARD = re.compile(r"PAYPAL \*(\S+)")

# Payees that are a card payment provider itself, never a merchant of its own. Matched on
# the whole name, so that a merchant merely called like one ("Adyen Kantine") stays.
PROVIDER = re.compile(r"(?i)^(?:adyen n\.?v\.?|dz bank ag|worldline(?: sweden ab)?|nexi germany gmbh"
                      r"|payone(?: gmbh)?(?: i\.a\. von .+)?|sumup|concardis gmbh"
                      r"|stripe(?: payments europe.*)?)$")
# Where the merchant part of a card payment's description ends: the card timestamp, as
# "2026-12-28T11:04" (often after "; ") or "31.03.2026 / 09:47" or "26.10.2026 um 18:38".
# A run of eight or more digits is a terminal or card number that some providers put
# right after the name instead of an address.
CARD_TIME = re.compile(r";?\s*(?:\d{4}-\d\d-\d\dT\d\d:\d\d|\d\d\.\d\d\.\d{4}\s*(?:/|um)\s|\d{8,})")


def _letters(segment):
    """(letters without spaces, gaps followed by a space, gaps at an unresolved break)."""
    letters, spaces, breaks = [], set(), set()
    for ch in segment.strip(MARK + " "):
        if ch == " ":
            if letters:
                spaces.add(len(letters) - 1)
        elif ch == MARK:
            if letters:
                breaks.add(len(letters) - 1)
        else:
            letters.append(ch)
    return letters, spaces, breaks


def _unwrap(description):
    """Undo a cut into LINE-wide lines joined with single spaces, if that is what happened.

    Such a join puts a space at every LINE+1-th position. When all of them are spaces the
    description is taken to be joined that way and they are removed, which restores split
    words exactly. A description that merely happens to have spaces there would lose them;
    that only respaces a name, it never picks a different merchant.
    """
    cuts = range(LINE, len(description), LINE + 1)
    if not cuts or any(description[i] != " " for i in cuts):
        return description
    return "".join(description[i:i + LINE] for i in range(0, len(description), LINE + 1))


def merchant(description):
    """The merchant a PayPal payment went to, or None when the description names none.

    Banks wrap the description at a fixed width, and the merchant appears at least twice
    in it, wrapped at different places. Two habits need opposite repairs:

    - joining lines with "; " drops a space that falls on the break and splits words that
      straddle it; real spaces are exact, so a break takes whatever another copy shows at
      that place. Where every copy breaks at the same place, a capital letter after a
      lower-case one is read as the start of a new word - a guess, but one that only
      decides how a name is spaced, never which merchant it is;
    - joining lines with a space inserts spaces that were never there; they sit at fixed
      positions and are removed first, and of what is left a space is real only if every
      copy has it.
    """
    m = CARD.search(description)
    if m:
        return m.group(1)
    joined_with_marks = "; " in description
    text = description.replace("; ", MARK) if joined_with_marks else _unwrap(description)
    first = FIRST.search(text)
    if not first or not first.group(1).replace(MARK, "").strip():
        return None
    letters, spaces, breaks = _letters(first.group(1))
    copies = [_letters(c.group(1)) for c in FIRST.finditer(text)]
    copies += [_letters(c.group(1)) for c in SECOND.finditer(text)]
    copies = [c for c in copies if c[0] == letters]
    if joined_with_marks:
        for gap in breaks:
            if any(gap in c[1] for c in copies):
                spaces.add(gap)
            elif all(gap in c[2] for c in copies) and gap + 1 < len(letters) \
                    and letters[gap].islower() and letters[gap + 1].isupper():
                spaces.add(gap)
    else:
        for _, other_spaces, _ in copies:
            spaces &= other_spaces
    out = []
    for i, ch in enumerate(letters):
        out.append(ch)
        if i in spaces:
            out.append(" ")
    return "".join(out).strip() or None


def card_merchant(description):
    """The merchant a card payment through a payment provider went to, or None.

    The description starts with the merchant, then its address after a "/", then the
    card timestamp; only the name before the first "/" is kept, so that one merchant's
    payments meet under one payee although the banks cut the address at different
    places. A leading "." is a provider's separator, not part of the name.
    """
    head = CARD_TIME.split(description or "", maxsplit=1)[0].split("/", 1)[0]
    head = re.sub(r"\s+", " ", head.strip().lstrip(".")).strip().rstrip(" -,")
    return head if re.search(r"[A-Za-z]", head) else None


def preferred(payees):
    """Id of the most readable of several spellings: spaced, then mixed case, then oldest.

    A bracketed IBAN and trailing separators (" -", ".") are left out of the comparison:
    they add a space or a character without making the name any more readable.
    """
    def score(item):
        pid, name = item
        plain = IBAN_SUFFIX.sub("", name).rstrip(" -./")
        mixed = any(c.islower() for c in plain) and plain[:1].isupper()
        return (plain.count(" "), mixed, plain == name, -int(pid))
    return max(payees.items(), key=score)[0]


def plan(groups, payees=None, ignore_ids=(), own_ibans=()):
    """Payee changes for single-split withdrawals.

    payees     - existing expense accounts, id -> name. A merchant that already has one,
                 in whatever spelling, is booked onto it rather than onto a new account.
    ignore_ids - payee ids kept apart on purpose although their names fold together
                 (someone holding two accounts at one bank); they are never merged.
    own_ibans  - IBANs of your own accounts. Payees named after one of them are the
                 per-account self-payees and differ only in that IBAN; they are left alone.
    """
    skip = {str(i) for i in ignore_ids}
    by_key = spellings(payees, ignore_ids, own_ibans)
    changes, seen = [], set()
    for g in groups:
        txs = g["attributes"]["transactions"]
        if g["id"] in seen or len(txs) != 1:
            continue
        seen.add(g["id"])
        s = txs[0]
        old = s.get("destination_name") or ""
        if (s["type"] != "withdrawal" or str(s.get("destination_id")) in skip
                or carries_own_iban(old, own_ibans)):
            continue
        # A PayPal payment with no merchant in its text (a private payee, or a bank that
        # cuts the text short) keeps its PayPal name, so that like any other payee it
        # still moves onto the readable spelling when a bank created a second one.
        if PAYPAL.search(old):
            name = merchant(s.get("description") or "") or old
        elif PROVIDER.match(old.strip()):
            name = card_merchant(s.get("description") or "") or old
        else:
            name = old
        if not name:
            continue
        change = {"group": g["id"], "journal": s["transaction_journal_id"],
                  "date": s["date"][:10], "amount": s["amount"], "old": old, "new": name}
        known = by_key.get(payee_key(name))
        if known:
            change["payee_id"] = preferred(known)
            change["new"] = known[change["payee_id"]]
            if change["payee_id"] == str(s.get("destination_id")):
                continue
        if change["new"] != old:
            changes.append(change)
    return changes


def spellings(payees, ignore_ids=(), own_ibans=()):
    """payee_key -> {id: name} for the payees that may be merged.

    Payees kept apart on purpose (ignore_ids) and self-payees named after an own IBAN
    are left out, so they never join a group.
    """
    skip = {str(i) for i in ignore_ids}
    by_key = {}
    for pid, name in (payees or {}).items():
        if str(pid) not in skip and not carries_own_iban(name, own_ibans):
            by_key.setdefault(payee_key(name), {})[pid] = name
    return by_key


def emptied_spellings(payees, ignore_ids=(), own_ibans=()):
    """Ids of payee accounts that are a second spelling of a merchant kept elsewhere.

    The nightly window only shows recent bookings, so older ones on a second spelling
    would stay behind and keep the merchant split. These accounts are emptied completely
    instead; once empty they cost one listing per night.
    """
    return {pid for group in spellings(payees, ignore_ids, own_ibans).values() if len(group) > 1
            for pid in group if pid != preferred(group)}


def payload(change):
    target = ({"destination_id": change["payee_id"]} if "payee_id" in change
              else {"destination_name": change["new"]})
    return {"apply_rules": False, "fire_webhooks": False,
            "transactions": [{"transaction_journal_id": change["journal"], **target}]}


def main():
    window = int(os.environ.get("PAYEE_TIDY_WINDOW_DAYS", "90"))
    dry_run = os.environ.get("PAYEE_TIDY_DRY_RUN", "false").lower() == "true"
    ignore_ids = json.loads(os.environ.get("PAYEE_TIDY_IGNORE_IDS") or "[]")
    today = datetime.date.today()
    since = (today - datetime.timedelta(days=window)).isoformat()
    groups = fetch_all(f"/api/v1/transactions?type=withdrawal&start={since}&end={today.isoformat()}"
                       f"&limit=500")
    payees = {a["id"]: a["attributes"]["name"]
              for a in fetch_all("/api/v1/accounts?type=expense&limit=500")}
    own = read_own_ibans(a for kind in ("asset", "liabilities")
                         for a in api(f"/api/v1/accounts?type={kind}&limit=500")["data"])
    groups += [g for pid in sorted(emptied_spellings(payees, ignore_ids, own))
               for g in fetch_all(f"/api/v1/accounts/{pid}/transactions?type=withdrawal&limit=500")]
    changes = plan(groups, payees, ignore_ids, own)
    print(f"window {since} .. {today}: {len(groups)} withdrawals, {len(changes)} payees to change")
    failed = 0
    for c in changes:
        label = f"g{c['group']} {c['date']} {float(c['amount']):.2f}: {c['old']} -> {c['new']}"
        if dry_run:
            print("would set", label)
            continue
        try:
            api(f"/api/v1/transactions/{c['group']}", "PUT", payload(c))
            print("set", label)
        except urllib.error.HTTPError as e:
            failed += 1
            print(f"FAILED {label}: HTTP {e.code} {e.read()[:200]!r}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
