"""Spoken-English rule compiler following Night Watch Rule Language §1 & §2."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from .keywords import ALL_FACT_KEYWORDS, DECISIONS, FRAUD_REASONS


class CompilationError(Exception):
    """Raised when a ruleset or rule text cannot be compiled (HTTP 422)."""


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    decision: str
    reason: str
    freeze: bool
    stop: bool


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule]  # Enabled rules sorted by (priority, id), or all rules?
    all_rules: list[CompiledRule]


_REASON_PHRASES: list[tuple[str, str]] = [
    (r"as\s+(?:an?\s+)?account\s+takeover", "ACCOUNT_TAKEOVER"),
    (r"as\s+mule\s+activity", "MULE_ACTIVITY"),
    (r"as\s+(?:a\s+)?social\s+engineering\s+scam", "SOCIAL_ENGINEERING_SCAM"),
    (r"as\s+card\s+testing", "CARD_TESTING"),
    (r"as\s+(?:a\s+)?dormant\s+reactivation", "DORMANT_REACTIVATION"),
    (r"with\s+no\s+fraud\s+reason", "NONE"),
]

_EVENT_TYPE_PHRASES: list[tuple[str, str]] = [
    ("incoming remittance", "REMITTANCE_IN"),
    ("remittance", "REMITTANCE_IN"),
    ("salary credit", "SALARY_CREDIT"),
    ("mfs cash-out", "MFS_CASHOUT"),
    ("mfs cash out", "MFS_CASHOUT"),
    ("cash-out", "MFS_CASHOUT"),
    ("card payment", "CARD_TXN"),
    ("bill payment", "BILL_PAY"),
    ("device change", "DEVICE_CHANGE"),
    ("password reset", "PASSWORD_RESET"),
    ("beneficiary add", "BENEFICIARY_ADD"),
    ("analyst verdict", "ANALYST_VERDICT"),
    ("sim swap", "SIM_SWAP"),
    ("transfer", "TRANSFER"),
    ("login", "LOGIN"),
]

_SEGMENT_PHRASES: list[tuple[str, str]] = [
    ("expat family", "EXPAT_FAMILY"),
    ("expat_family", "EXPAT_FAMILY"),
    ("student", "STUDENT"),
    ("salaried", "SALARIED"),
    ("business", "BUSINESS"),
    ("elderly", "ELDERLY"),
    ("general", "GENERAL"),
]

_AGE_BAND_PHRASES: list[tuple[str, str]] = [
    ("18-25", "18-25"),
    ("18 to 25", "18-25"),
    ("26-35", "26-35"),
    ("26 to 35", "26-35"),
    ("36-45", "36-45"),
    ("36 to 45", "36-45"),
    ("46-59", "46-59"),
    ("46 to 59", "46-59"),
    ("60+", "60+"),
    ("60 or more", "60+"),
    ("aged 60 or more", "60+"),
]

_RAIL_PHRASES: list[tuple[str, str]] = [
    ("npsb", "NPSB"),
    ("beftn", "BEFTN"),
    ("rtgs", "RTGS"),
    ("internal", "INTERNAL"),
]


class _Masker:
    """Masks quoted strings and parenthetical explanations so structural splitters are safe."""

    def __init__(self, text: str) -> None:
        self.quotes: list[str] = []
        self.parens: list[str] = []
        self.masked = self._mask(text)

    def _mask(self, text: str) -> str:
        # Step 1: mask double-quoted strings (allowing escaped quotes if any)
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            if text[i] == '"':
                j = i + 1
                buf: list[str] = []
                while j < n:
                    if text[j] == "\\" and j + 1 < n:
                        buf.append(text[j + 1])
                        j += 2
                    elif text[j] == '"':
                        break
                    else:
                        buf.append(text[j])
                        j += 1
                if j >= n:
                    raise CompilationError("Unterminated double-quoted string")
                idx = len(self.quotes)
                self.quotes.append("".join(buf))
                out.append(f"__Q{idx}__")
                i = j + 1
            else:
                out.append(text[i])
                i += 1
        s = "".join(out)

        # Step 2: mask parenthetical clarifications (...)
        out2: list[str] = []
        i = 0
        n = len(s)
        while i < n:
            if s[i] == "(":
                depth = 1
                j = i + 1
                while j < n and depth > 0:
                    if s[j] == "(":
                        depth += 1
                    elif s[j] == ")":
                        depth -= 1
                    j += 1
                if depth != 0:
                    raise CompilationError("Unmatched parenthesis")
                idx = len(self.parens)
                self.parens.append(s[i + 1 : j - 1])
                out2.append(f"__P{idx}__")
                i = j
            else:
                out2.append(s[i])
                i += 1
        return "".join(out2)

    def unmask_quotes(self, s: str) -> str:
        return re.sub(r"__Q(\d+)__", lambda m: f'"{self.quotes[int(m.group(1))]}"', s)

    def unmask_all(self, s: str) -> str:
        s = re.sub(r"__P(\d+)__", lambda m: f"({self.parens[int(m.group(1))]})", s)
        return self.unmask_quotes(s)


def _extract_outcome_and_stop(masked_text: str) -> tuple[str, str, str, bool, bool]:
    """Extract condition text, decision, reason, freeze, stop from masked rule text."""
    text = masked_text.strip()

    # 1. Extract stop flag (always said per §1.7)
    stop: Optional[bool] = None
    stop_true_pat = re.compile(
        r"(?:,?\s*(?:and|then)\s+|\.\s*(?:Once\s+(?:that|this|it)\s+matches,?\s*|If\s+it\s+matches,?\s*)?)?(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\.?",
        re.IGNORECASE,
    )
    stop_false_pat = re.compile(
        r"(?:,?\s*(?:and|then)\s+|\.\s*(?:Once\s+(?:that|this|it)\s+matches,?\s*|If\s+it\s+matches,?\s*)?)?keep\s+checking\s+the\s+rest\.?",
        re.IGNORECASE,
    )

    m_true = stop_true_pat.search(text)
    m_false = stop_false_pat.search(text)
    if m_true and not m_false:
        stop = True
        text = (text[: m_true.start()] + " " + text[m_true.end() :]).strip()
    elif m_false and not m_true:
        stop = False
        text = (text[: m_false.start()] + " " + text[m_false.end() :]).strip()
    else:
        raise CompilationError("Missing or ambiguous stop clause")

    # Clean leftover trailing connectors/punctuation
    text = re.sub(r"[,\s.]+$", "", text).strip()

    # 2. Extract outcome clause (decision + reason + optional freeze)
    outcome_pat = re.compile(
        r"(?:,?\s*(?:then\s+)?)?"
        r"\b(?P<dec>approve|hold|decline)\s+it\b"
        r"(?:\s+for\s+the\s+analysts)?"
        r"(?P<mid>(?:\s*,?\s*(?:and\s+)?freeze\s+the\s+account,?|\s+for\s+the\s+analysts)*)"
        r",?\s*(?P<reason>"
        r"as\s+(?:an?\s+)?account\s+takeover"
        r"|as\s+mule\s+activity"
        r"|as\s+(?:a\s+)?social\s+engineering\s+scam"
        r"|as\s+card\s+testing"
        r"|as\s+(?:a\s+)?dormant\s+reactivation"
        r"|with\s+no\s+fraud\s+reason"
        r")"
        r"(?P<post>(?:\s*,?\s*(?:and\s+)?freeze\s+the\s+account,?|\s+for\s+the\s+analysts)*)",
        re.IGNORECASE,
    )

    m_out = outcome_pat.search(text)
    if not m_out:
        raise CompilationError("Missing or invalid outcome clause")

    dec_word = m_out.group("dec").upper()
    if dec_word not in DECISIONS:
        raise CompilationError(f"Invalid decision: {dec_word}")

    reason_text = m_out.group("reason").lower()
    reason = None
    for pat, code in _REASON_PHRASES:
        if re.fullmatch(pat, reason_text, re.IGNORECASE):
            reason = code
            break
    if reason is None or reason not in FRAUD_REASONS:
        raise CompilationError(f"Invalid reason: {reason_text}")

    freeze_blob = (m_out.group("mid") + " " + m_out.group("post")).lower()
    freeze = "freeze the account" in freeze_blob
    if freeze and dec_word != "DECLINE":
        raise CompilationError("Freeze is only valid on DECLINE rules")

    before = text[: m_out.start()].strip()
    after = text[m_out.end() :].strip()

    if before and not after:
        # Condition-first: "If <COND>, then <OUTCOME>"
        cond_text = re.sub(r"^(?:if|when|whenever)\s+", "", before, flags=re.IGNORECASE).strip()
    elif after and not before:
        # Outcome-first: "<OUTCOME> when <COND>"
        cond_text = re.sub(r"^(?:when|if|whenever)\s+", "", after, flags=re.IGNORECASE).strip()
    elif before and after:
        # Unusual split: join if one was just a prefix
        if re.fullmatch(r"(?:then|so)", before, re.IGNORECASE):
            cond_text = re.sub(r"^(?:when|if|whenever)\s+", "", after, flags=re.IGNORECASE).strip()
        else:
            raise CompilationError("Ambiguous condition placement around outcome")
    else:
        raise CompilationError("Missing condition")

    cond_text = cond_text.strip(" .,;")
    if not cond_text:
        raise CompilationError("Empty condition")

    return cond_text, dec_word, reason, freeze, stop


def _split_top_level_items(s: str, masker: _Masker) -> list[str]:
    """Split a colon-list like 'A, B, and C' or 'A, B, or C' at depth 0."""
    # Protect 'is one of ...', 'is none of ...', 'contains any of these...' value lists,
    # plus nested both/either/group phrases!
    items: list[str] = []
    tokens = _scan_top_level_delims(s, mode="list")
    for tok in tokens:
        t = tok.strip(" ,;")
        if t:
            items.append(t)
    return items


def _scan_top_level_delims(s: str, mode: str) -> list[str]:
    """
    Split string s at depth 0 respecting:
    - nested 'both ... and ...' and 'either ... or ...'
    - value lists after 'is one of', 'is none of', 'contains any of'
    - 'X or more', 'X or less', 'missing or null'
    mode='list': split on ', and ', ', or ', ', ', '; ' at depth 0
    mode='and': split on top-level ', and ' or ' and '
    mode='or': split on top-level ', or ' or ' or '
    """
    n = len(s)
    i = 0
    depth_both = 0
    depth_either = 0
    in_value_list = False
    last_split = 0
    parts: list[str] = []

    def word_at(pos: int, pat: str) -> Optional[re.Match[str]]:
        if pos > 0 and s[pos - 1].isalnum():
            return None
        return re.match(pat, s[pos:], re.IGNORECASE)

    while i < n:
        ch = s[i]
        # Track value lists introduced by 'is one of', 'is none of', 'contains any of'
        if not in_value_list:
            m_vl = word_at(
                i,
                r"(?:is\s+one\s+of(?:\s+these)?|is\s+none\s+of(?:\s+these)?|contains\s+any\s+of(?:\s+these)?(?:,\s*ignoring\s+case)?)\s*:",
            )
            if m_vl:
                in_value_list = True
                i += m_vl.end()
                continue
        else:
            # Value list continues across quoted items / commas until ';' or ' and ' / ' or ' after last item?
            # Wait: in §1.7, list items are quoted/numbers/enums separated by commas and 'or'/'and'.
            # Usually a value list ends at ';' or at end of clause, OR when a new condition verb appears.
            # Actually, if a list is inside 'all of these:' or 'both ... and ...', how does the list end?
            # Typically: '... is one of: "A", "B", and ...' -> wait: §1.7 says:
            # 'Every element, in order: "is one of", "is none of", also for a list of one element ("is none of these: \"BD\"")'
            # Let's exit value_list if we see ', and ' followed by a fact starter or ';' or end!
            if ch == ";":
                in_value_list = False
                if mode == "list" and depth_both == 0 and depth_either == 0:
                    parts.append(s[last_split:i])
                    last_split = i + 1
                i += 1
                continue
            m_vl_end = re.match(
                r",?\s+(?:and|or)\s+(?:on\s+top\s+of\b|both\b|either\b|all\s+of\b|any\s+(?:one\s+)?of\b|it\s+is\s+not\b|the\s+|it'?s\b|it\s+is\b|an?\s+)",
                s[i:],
                re.IGNORECASE,
            )
            if m_vl_end:
                in_value_list = False
                # fall through to check split at i!

        if not in_value_list:
            if word_at(i, r"both\b(?!\s+of\b)"):
                depth_both += 1
                i += 4
                continue
            if word_at(i, r"either\b(?!\s+of\b)"):
                depth_either += 1
                i += 6
                continue

            # Ignore 'X or more' / 'X or less' / 'missing or null' / 'city or district' / 'transfer(s) or login(s)' / etc.
            m_ignore_or = re.match(
                r"\s*\b(?:or\s+(?:more|less|null|district|logins?|transfers?|mfs\s+cash-?outs?|card\s+payments?|bill\s+payments?)|missing\s+or\s+null)\b",
                s[i:],
                re.IGNORECASE,
            )
            if m_ignore_or and (s[i] in " \t" or i == 0 or not s[i - 1].isalnum()):
                i += m_ignore_or.end()
                continue

            # Check closing 'and' for depth_both
            if depth_both > 0:
                m_and = re.match(r",?\s*\band\b\s+", s[i:], re.IGNORECASE)
                if m_and and (s[i] in " ,\t" or i == 0 or not s[i - 1].isalnum()):
                    depth_both -= 1
                    i += m_and.end()
                    continue

            # Check closing 'or' for depth_either
            if depth_either > 0:
                m_or = re.match(r",?\s*\bor\b\s+", s[i:], re.IGNORECASE)
                if m_or and (s[i] in " ,\t" or i == 0 or not s[i - 1].isalnum()):
                    depth_either -= 1
                    i += m_or.end()
                    continue

            if depth_both == 0 and depth_either == 0 and (s[i] in " ,;\t" or i == 0 or not s[i - 1].isalnum()):
                if mode == "list":
                    m_sep = re.match(
                        r"(?:,\s*(?:and|or)\s+(?:on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s+)?|;\s*|,\s+)",
                        s[i:],
                        re.IGNORECASE,
                    )
                    if m_sep:
                        parts.append(s[last_split:i])
                        last_split = i + m_sep.end()
                        i = last_split
                        continue
                elif mode == "and":
                    m_sep = re.match(
                        r"(?:,\s*and\s+(?:on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s+)?|\s+and\s+)",
                        s[i:],
                        re.IGNORECASE,
                    )
                    if m_sep:
                        parts.append(s[last_split:i])
                        last_split = i + m_sep.end()
                        i = last_split
                        continue
                elif mode == "or":
                    m_sep = re.match(r"(?:,\s*or\s+|\s+or\s+)", s[i:], re.IGNORECASE)
                    if m_sep:
                        parts.append(s[last_split:i])
                        last_split = i + m_sep.end()
                        i = last_split
                        continue

        i += 1

    parts.append(s[last_split:])
    return [p.strip() for p in parts if p.strip()]


def _split_binary_combinator(s: str, kw: str) -> Optional[tuple[str, str]]:
    """For 'both <A> and <B>' or 'either <A> or <B>', split at the matching top-level kw."""
    n = len(s)
    i = 0
    depth_both = 0
    depth_either = 0
    in_value_list = False

    def word_at(pos: int, pat: str) -> Optional[re.Match[str]]:
        if pos > 0 and s[pos - 1].isalnum():
            return None
        return re.match(pat, s[pos:], re.IGNORECASE)

    while i < n:
        if not in_value_list:
            m_vl = word_at(
                i,
                r"(?:is\s+one\s+of(?:\s+these)?|is\s+none\s+of(?:\s+these)?|contains\s+any\s+of(?:\s+these)?(?:,\s*ignoring\s+case)?)\s*:",
            )
            if m_vl:
                in_value_list = True
                i += m_vl.end()
                continue
        else:
            if s[i] == ";":
                in_value_list = False
                i += 1
                continue
            m_vl_end = re.match(
                r",?\s+\b(?:and|or)\b\s+(?:on\s+top\s+of\b|both\b|either\b|all\s+of\b|any\s+(?:one\s+)?of\b|it\s+is\s+not\b|the\s+|it'?s\b|it\s+is\b|an?\s+)",
                s[i:],
                re.IGNORECASE,
            )
            if m_vl_end:
                in_value_list = False

        if not in_value_list:
            if word_at(i, r"both\b(?!\s+of\b)"):
                depth_both += 1
                i += 4
                continue
            if word_at(i, r"either\b(?!\s+of\b)"):
                depth_either += 1
                i += 6
                continue

            m_ignore_or = re.match(
                r"\s*\b(?:or\s+(?:more|less|null|district|logins?|transfers?|mfs\s+cash-?outs?|card\s+payments?|bill\s+payments?)|missing\s+or\s+null)\b",
                s[i:],
                re.IGNORECASE,
            )
            if m_ignore_or and (s[i] in " \t" or i == 0 or not s[i - 1].isalnum()):
                i += m_ignore_or.end()
                continue

            if kw == "and":
                m_kw = re.match(r",?\s*\band\b\s+", s[i:], re.IGNORECASE)
                if m_kw:
                    if depth_both == 0 and depth_either == 0:
                        left = s[:i].strip(" ,")
                        right = s[i + m_kw.end() :].strip(" ,")
                        if left and right:
                            return left, right
                    elif depth_both > 0:
                        depth_both -= 1
                    i += m_kw.end()
                    continue
                m_or = re.match(r",?\s*\bor\b\s+", s[i:], re.IGNORECASE)
                if m_or and depth_either > 0:
                    depth_either -= 1
                    i += m_or.end()
                    continue
            elif kw == "or":
                m_kw = re.match(r",?\s*\bor\b\s+", s[i:], re.IGNORECASE)
                if m_kw:
                    if depth_both == 0 and depth_either == 0:
                        left = s[:i].strip(" ,")
                        right = s[i + m_kw.end() :].strip(" ,")
                        if left and right:
                            return left, right
                    elif depth_either > 0:
                        depth_either -= 1
                    i += m_kw.end()
                    continue
                m_and = re.match(r",?\s*\band\b\s+", s[i:], re.IGNORECASE)
                if m_and and depth_both > 0:
                    depth_both -= 1
                    i += m_and.end()
                    continue
        i += 1
    return None


def _parse_condition(s: str, masker: _Masker) -> dict[str, Any]:
    s = s.strip(" ,;")
    if not s:
        raise CompilationError("Empty condition")

    # Strip filler prefixes
    s = re.sub(r"^(?:on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s*,?\s*)", "", s, flags=re.IGNORECASE).strip()

    # Empty group phrasings (must match the entire condition expression)
    if re.fullmatch(
        r"all\s+of\s+an\s+empty\s+list\s+of\s+conditions\s+are\s+met(?:,\s*which\s+is\s+always\s+true)?|all\s+of\s+an\s+empty\s+list\s+of\s+conditions",
        s,
        re.IGNORECASE,
    ):
        return {"all": []}
    if re.fullmatch(
        r"any(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions\s+is\s+met(?:,\s*which\s+is\s+always\s+false)?|any(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions",
        s,
        re.IGNORECASE,
    ):
        return {"any": []}

    # Check if top-level starts with 'it is not the case that'
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, re.IGNORECASE)
    if m_not:
        inner = m_not.group(1).strip()
        # Check if outer 'all'/'any' joins a negated leaf with another clause, e.g.:
        # "it is not the case that A, and B" (where inner doesn't begin with a group intro)
        has_group_intro = bool(
            re.match(
                r"^(?:both\b|either\b|all\s+of\b|any\s+(?:one\s+)?of\b|at\s+least\s+one\s+of\b|(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+things)",
                inner,
                re.IGNORECASE,
            )
        )
        if not has_group_intro:
            and_parts = _scan_top_level_delims(s, mode="and")
            if len(and_parts) > 1:
                return {"all": [_parse_condition(p, masker) for p in and_parts]}
            or_parts = _scan_top_level_delims(s, mode="or")
            if len(or_parts) > 1:
                return {"any": [_parse_condition(p, masker) for p in or_parts]}
        return {"not": _parse_condition(inner, masker)}

    # Colon-introduced groups: 'all of these:', 'N things come together:', 'any one of these:'
    m_all_grp = re.match(
        r"^(?:all\s+of\s+(?:these|the\s+following)|(?:when\s+|where\s+)?(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        re.IGNORECASE,
    )
    if m_all_grp:
        items = _split_top_level_items(m_all_grp.group(1), masker)
        if not items:
            return {"all": []}
        return {"all": [_parse_condition(item, masker) for item in items]}

    m_any_grp = re.match(
        r"^(?:any(?:\s+one)?\s+of\s+(?:these|the\s+following)|at\s+least\s+one\s+of\s+(?:these|the\s+following))\s*:\s*(.+)$",
        s,
        re.IGNORECASE,
    )
    if m_any_grp:
        items = _split_top_level_items(m_any_grp.group(1), masker)
        if not items:
            return {"any": []}
        return {"any": [_parse_condition(item, masker) for item in items]}

    # Check top-level flat 'and' / 'or' BEFORE 'both'/'either' if there's an outer conjunction
    # Wait: if s starts with 'both ' and the matching 'and' splits the whole string, use both..and.
    # Otherwise, e.g. 'both A and B, and C' -> top-level 'and' splits into ['both A and B', 'C']!
    and_parts = _scan_top_level_delims(s, mode="and")
    if len(and_parts) > 1:
        return {"all": [_parse_condition(p, masker) for p in and_parts]}

    or_parts = _scan_top_level_delims(s, mode="or")
    if len(or_parts) > 1:
        return {"any": [_parse_condition(p, masker) for p in or_parts]}

    # 'both <A> and <B>'
    m_both = re.match(r"^both\s+(.+)$", s, re.IGNORECASE)
    if m_both:
        split = _split_binary_combinator(m_both.group(1), "and")
        if split:
            return {"all": [_parse_condition(split[0], masker), _parse_condition(split[1], masker)]}

    # 'either <A> or <B>'
    m_either = re.match(r"^either\s+(.+)$", s, re.IGNORECASE)
    if m_either:
        split = _split_binary_combinator(m_either.group(1), "or")
        if split:
            return {"any": [_parse_condition(split[0], masker), _parse_condition(split[1], masker)]}

    # Otherwise, must be a single leaf condition!
    return _parse_leaf(s, masker)


def _parse_typed_value(raw: str, masker: _Masker, fact_hint: Optional[str] = None) -> Any:
    """Parse a single scalar value respecting §1.7 explicit type prefixes and quotes."""
    t = raw.strip(" .,;")

    # Explicit typed string: 'the string "7000"' or 'the string __Q0__'
    m_str = re.match(r"^(?:the\s+)?string\s+__Q(\d+)__$", t, re.IGNORECASE)
    if m_str:
        return masker.quotes[int(m_str.group(1))]

    # Explicit typed number: 'the number 1'
    m_num = re.match(r"^(?:the\s+)?number\s+(-?\d+)$", t, re.IGNORECASE)
    if m_num:
        return int(m_num.group(1))

    # Explicit typed boolean: 'the boolean true'
    m_bool = re.match(r"^(?:the\s+)?boolean\s+(true|false)$", t, re.IGNORECASE)
    if m_bool:
        return m_bool.group(1).lower() == "true"

    # Quoted string __Q0__
    m_q = re.fullmatch(r"__Q(\d+)__", t)
    if m_q:
        return masker.quotes[int(m_q.group(1))]

    # Boolean literals
    if re.fullmatch(r"true", t, re.IGNORECASE):
        return True
    if re.fullmatch(r"false", t, re.IGNORECASE):
        return False

    # Null literal
    if re.fullmatch(r"null", t, re.IGNORECASE):
        return None

    # Integer with optional units
    m_int = re.fullmatch(r"(-?\d+)(?:\s*(?:Taka|minutes|minute|days|day|%))?", t, re.IGNORECASE)
    if m_int:
        return int(m_int.group(1))

    # Plain-word published enums (Rail, Segment, AgeBand, EntryMode, Verdict, EventType)
    tl = t.lower()
    if fact_hint == "event.rail" or fact_hint is None:
        for phrase, val in _RAIL_PHRASES:
            if tl == phrase or tl == f"sent by {phrase}" or tl == f"over {phrase}":
                return val
    if fact_hint == "event.customer.segment" or fact_hint is None:
        for phrase, val in _SEGMENT_PHRASES:
            if phrase in tl:
                return val
    if fact_hint == "event.customer.age_band" or fact_hint is None:
        for phrase, val in _AGE_BAND_PHRASES:
            if phrase in tl:
                return val
    if fact_hint == "event.entry_mode" or fact_hint is None:
        if "online" in tl:
            return "ONLINE"
        if "pos" in tl or "point of sale" in tl:
            return "POS"
    if fact_hint == "event.verdict" or fact_hint is None:
        if "fraud" in tl:
            return "FRAUD"
        if "legit" in tl:
            return "LEGIT"
    if fact_hint == "event.type" or fact_hint is None:
        for phrase, val in _EVENT_TYPE_PHRASES:
            if phrase in tl:
                return val

    # Exact uppercase enum token fallback (e.g. RTGS, ONLINE, GROCERY)
    if re.fullmatch(r"[A-Z0-9_+-]+", t):
        return t

    raise CompilationError(f"Cannot parse value: {masker.unmask_all(raw)}")


def _parse_value_list(raw: str, masker: _Masker, fact_hint: Optional[str] = None) -> list[Any]:
    """Parse list items from 'is one of ...' / 'is none of ...' / 'contains any of ...'."""
    t = raw.strip(" .,;")
    if re.search(r"\ban\s+empty\s+list\b", t, re.IGNORECASE):
        return []

    # Split on commas and 'or' / 'and' between items (outside quotes)
    # Note: quoted items are __Q0__, __Q1__ so commas/and/or inside quotes are already protected!
    tokens = re.split(r"\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+", t, flags=re.IGNORECASE)
    vals: list[Any] = []
    for tok in tokens:
        tok = tok.strip(" ,.")
        if not tok:
            continue
        vals.append(_parse_typed_value(tok, masker, fact_hint=fact_hint))
    return vals


def _extract_minutes(s: str) -> Optional[int]:
    m = re.search(r"\b(\d+)\s+minutes?\b", s, re.IGNORECASE)
    return int(m.group(1)) if m else None


def _identify_fact(subject_full: str, parens_text: str) -> Optional[str]:
    """Map an English fact/feature/event-field phrase to a §2 keyword (or 'unknown.<slug>')."""
    s = f"{subject_full} {parens_text}".lower()
    s = re.sub(r"\s+", " ", s).strip()

    # 1. Built-in facts
    if "available balance" in s or "balance of" in s or "could still spend" in s or s in ("balance", "the balance", "account balance", "the account balance"):
        return "account.balance"
    if re.search(r"\bhour\b", s) and ("dhaka" in s or "clock" in s or "event happened" in s or "transaction" in s or s in ("the hour", "hour")):
        return "txn.hour"
    if ("home city" in s or "home geo" in s or "usual city" in s) and ("whether" in s or "is " in s or "same as" in s or "matches" in s) and "customer's home" in s:
        if "customer's usual city or district" in s or s in ("the customer's home city", "customer's home geo", "home geo", "the customer's home geo", "the customer's usual city or district"):
            return "event.customer.home_geo"
        return "txn.geo_is_home"
    if "percentage" in s or "percent" in s or "pct" in s:
        if "monthly" in s or "average" in s:
            return "txn.amount_pct_of_monthly_avg"
    if ("payee" in s or "counterparty" in s) and ("never paid before" in s or "is new" in s):
        return "counterparty.is_new"
    if ("days ago" in s or "how many days" in s) and "first paid" in s and "payee" in s:
        return "counterparty.first_seen_days"
    if "confirmed" in s and "fraud" in s and "payee" in s:
        return "counterparty.confirmed_fraud"
    if "beneficiary" in s and ("minutes" in s or "since" in s) and ("added" in s or "add" in s):
        return "counterparty.mins_since_beneficiary_add"

    # 2. Features: f.<name>
    mins = _extract_minutes(s)

    # Outgoing payments features (check BEFORE bill/card/MFS because outgoing payment text lists all 4 kinds)
    if "outgoing payment" in s or ("transfer" in s and "mfs cash-out" in s and "card payment" in s and "bill payment" in s):
        if "minutes" in s and ("since" in s or "ago" in s) and mins is None and "before" not in s:
            return "f.mins_since_out"
        if "since" in s and "latest" in s:
            return "f.mins_since_out"
        if "sum" in s or "total" in s or "total amount" in s:
            if mins == 30 and ("also counts" in s or "including this" in s or "including the current" in s):
                return "f.out_sum_30m_inc"
            if mins in (15, 30, 60, 90):
                return f"f.out_sum_{mins}m"
            return f"unknown.out_sum_{mins}m"
        if mins == 60:
            return "f.out_cnt_60m"
        if mins in (10, 15, 20, 25, 30):
            return f"f.out_count_{mins}m"
        return f"unknown.out_count_{mins}m"

    # MFS agents
    if ("different" in s or "distinct" in s) and "agent" in s:
        if mins == 90:
            return "f.agents_90m"
        return f"unknown.agents_{mins}m"

    # Bill payments count
    if "bill payment" in s and ("number of" in s or "how many" in s or "earlier" in s or "made" in s or "paid" in s or "sent" in s):
        if mins == 20:
            return "f.bills_20m"
        return f"unknown.bills_{mins}m"

    # Card features
    if "card payment" in s or ("card" in s and ("amount" in s or "number of" in s or "times" in s or "100" in s)):
        if "at most 100" in s or "100 taka or less" in s or "100 or less" in s or "small" in s:
            if mins == 10:
                return "f.small_card_10m"
            return f"unknown.small_card_{mins}m"
        if "largest" in s or "maximum" in s or "max" in s or "highest" in s:
            if mins == 120:
                return "f.card_max_120m"
            if mins == 30:
                return "f.card_max_30m"
            return f"unknown.card_max_{mins}m"
        if mins == 5:
            return "f.card_cnt_5m"
        if mins == 10:
            return "f.card_count_10m"
        if mins == 15:
            return "f.card_txn_15m"
        if mins == 30:
            return "f.card_30m"
        return f"unknown.card_cnt_{mins}m"

    # MFS cash-outs features
    if "mfs cash-out" in s or "mfs cash out" in s or "cash-out" in s:
        if "10000" in s and "device" in s:
            if mins == 60:
                return "f.dev_big_60m"
            return f"unknown.dev_big_{mins}m"
        if "memo" in s or "note" in s:
            return "f.last_out_memo"
        if "largest" in s or "maximum" in s or "max" in s or "highest" in s:
            if mins == 45:
                return "f.cash_max_45m"
            return f"unknown.cash_max_{mins}m"
        if "customer" in s and "account" not in s:
            if mins == 60:
                return "f.cash_count_60m"
            return f"unknown.cash_count_{mins}m"
        if mins == 10:
            return "f.cashouts_10m"
        return f"unknown.cashouts_{mins}m"

    # Device features
    if "device" in s:
        if "10000" in s and ("transfer" in s or "mfs" in s):
            return "f.dev_big_60m" if mins == 60 else f"unknown.dev_big_{mins}m"
        if "different" in s and "devices" in s and "login" in s:
            return "f.devices_60m" if mins == 60 else f"unknown.devices_{mins}m"
        if "different" in s and ("customer" in s or "people" in s or "user" in s):
            return "f.dev_people_60m" if mins == 60 else f"unknown.dev_people_{mins}m"
        if "failed" in s and "login" in s and "same device" in s:
            return "f.dev_fail_30m" if mins == 30 else f"unknown.dev_fail_{mins}m"
        if ("device change" in s or "moved the account" in s or "changed" in s) and ("minutes" in s or "since" in s or "ago" in s) and mins is None:
            return "f.mins_since_device_change"
        if "latest" in s and "device change" in s and ("new device" in s or "after the change" in s):
            return "f.new_device"

    # Login features
    if "failed" in s and ("login" in s or "log in" in s):
        if "same device" in s:
            return "f.dev_fail_30m" if mins == 30 else f"unknown.dev_fail_{mins}m"
        if "minutes" in s and ("since" in s or "ago" in s) and "in the" not in s:
            return "f.mins_since_fail"
        if mins == 25:
            return "f.failed_25m"
        if mins in (20, 30, 45, 60):
            return f"f.failed_logins_{mins}m"
        return f"unknown.failed_logins_{mins}m"
    if ("login" in s or "logged in" in s) and ("succeeded" in s or "successful" in s or "worked" in s) and ("minutes" in s or "since" in s or "ago" in s) and "whether" not in s:
        return "f.mins_since_login"

    # SIM swap
    if "sim" in s and ("swap" in s or "replaced" in s):
        return "f.mins_since_sim_swap"

    # Password reset
    if "password" in s and "reset" in s:
        if "method" in s:
            if "latest" in s or "earlier" in s or "last" in s:
                return "f.last_reset_method"
            return "event.method"
        if "minutes" in s or "since" in s or "ago" in s:
            return "f.mins_since_reset"

    # Customer amount over transfers or logins
    if ("sum" in s or "total" in s) and ("transfers or logins" in s or "logins or transfers" in s):
        return "f.cust_amt_60m" if mins == 60 else f"unknown.cust_amt_{mins}m"

    # Payee / counterparty sender counts
    if ("different" in s or "distinct" in s) and ("sender" in s or "payer" in s or "account" in s) and "payee" in s:
        if mins == 15:
            return "f.senders_15m"
        if mins == 30:
            return "f.cp_senders_30m"
        if mins == 60:
            if "also counts" in s or "including this" in s or "including the current" in s:
                return "f.senders_to_cp_60m"
            return "f.payers_60m"
        return f"unknown.senders_{mins}m"

    # New-payee transfer sum 90m
    if ("sum" in s or "total" in s) and "transfer" in s and ("never paid" in s or "new payee" in s or "first_seen" in s or "first paid" in s):
        return "f.out_new_sum_90m" if mins == 90 else f"unknown.out_new_sum_{mins}m"

    # Max transfer 60m
    if ("largest" in s or "maximum" in s or "max" in s or "highest" in s) and "transfer" in s:
        return "f.tr_max_60m" if mins == 60 else f"unknown.tr_max_{mins}m"

    # Last memo
    if "memo" in s and ("latest" in s or "earlier" in s or "last" in s):
        if "cash-out" in s or "cash out" in s or "outgoing" in s:
            return "f.last_out_memo"
        return "f.last_memo"

    # 3. Event fields: event.*
    if "event type" in s or "type of event" in s or "kind of event" in s:
        return "event.type"
    if "salary" in s and "source" in s:
        return "event.source"
    if "remittance" in s and ("country" in s or "came from" in s):
        return "event.source_country"
    if "biller" in s or "kind of bill" in s:
        return "event.biller_category"
    if "merchant" in s:
        if "country" in s:
            return "event.merchant.country"
        if "category" in s or "sells" in s:
            return "event.merchant.category"
        return "event.merchant.id"
    if "entry mode" in s or "how the card was used" in s:
        return "event.entry_mode"
    if "card" in s:
        return "event.card_id"
    if "agent" in s:
        return "event.agent_id"
    if "beneficiary" in s or "saved payee" in s:
        if "bank" in s:
            return "event.beneficiary.bank"
        if "name" in s:
            return "event.beneficiary.name"
        return "event.beneficiary.account_id"
    if "payee" in s or "counterparty" in s:
        if "bank" in s:
            return "event.counterparty.bank"
        if "name" in s:
            return "event.counterparty.name"
        if "first" in s and ("date" in s or "paid" in s or "seen" in s):
            return "event.counterparty.first_seen"
        return "event.counterparty.account_id"
    if "rail" in s:
        return "event.rail"
    if "memo" in s:
        return "event.memo"
    if "old device" in s or "device before" in s:
        return "event.old_device_id"
    if "new device" in s or "device after" in s:
        return "event.new_device_id"
    if "device" in s:
        return "event.device_id"
    if "whether the login" in s or "login worked" in s or "login succeeded" in s:
        return "event.success"
    if "ref_seq" in s or "referenced" in s or "earlier event the verdict is about" in s:
        return "event.ref_seq"
    if "verdict" in s:
        return "event.verdict"
    if "home" in s and ("city" in s or "district" in s or "geo" in s or "usual" in s):
        return "event.customer.home_geo"
    if "geo" in s or "city" in s or "district" in s or "where this event" in s or "location" in s:
        return "event.geo"
    if "segment" in s:
        return "event.customer.segment"
    if "age band" in s:
        return "event.customer.age_band"
    if "account was opened" in s or "account age" in s:
        return "event.customer.account_age_days"
    if "last active" in s:
        return "event.customer.last_active_days"
    if "average monthly outgoing" in s or "monthly outgoing" in s:
        return "event.customer.avg_monthly_out"
    if "customer" in s and ("id" in s or s in ("the customer", "customer")):
        return "event.customer.id"
    if "account" in s:
        return "event.account_id"
    if re.search(r"\bamount\b", s):
        return "event.amount"

    # Unknown concept (Rule Language §1.2 & §1.6 item 5: reads as missing fact, do NOT 422!)
    slug = re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:48]
    return f"unknown.{slug}" if slug else None


def _parse_leaf(clause: str, masker: _Masker) -> dict[str, Any]:
    s = clause.strip(" .,;")
    parens_all = " ".join(masker.parens[int(m.group(1))] for m in re.finditer(r"__P(\d+)__", s))
    s_no_p = re.sub(r"\s*__P\d+__\s*", " ", s).strip()
    s_no_p = re.sub(r"\s+", " ", s_no_p)
    sl = s_no_p.lower()

    # --- Shorthand boolean / enum leaves ---
    # 1. counterparty.is_new
    if re.search(r"(?:it'?s|it\s+is|is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:this\s+customer|they|the\s+customer)\s+(?:has|have)\s+never\s+paid\s+before", sl):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"\bpayee\s+(?:this\s+customer|they|the\s+customer)\s+(?:has|have)\s+never\s+paid\s+before\b", sl) and not re.search(r"\b(?:sum|total|amount|equals?|is\s+missing)\b", sl):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    # 2. counterparty.confirmed_fraud (when no explicit operator)
    if re.search(r"(?:payee|counterparty)\s+(?:is|has\s+been)\s+(?:a\s+)?confirmed\s+fraud(?:ster)?|analysts\s+have\s+confirmed\s+(?:this|the)\s+payee\s+as\s+a\s+fraudster", sl) and "whether" not in sl:
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}

    # 3. txn.geo_is_home (shorthand)
    if re.search(r"(?:made|happened|is)\s+(?:in|at|from)\s+(?:the\s+)?customer'?s\s+home\s+(?:city|district|geo)", sl) and "whether" not in sl and "not " not in sl:
        return {"fact": "txn.geo_is_home", "op": "eq", "value": True}

    # 4. event.success shorthand
    if re.fullmatch(r"(?:the\s+)?login\s+(?:worked|succeeded)", sl):
        return {"fact": "event.success", "op": "eq", "value": True}
    if re.fullmatch(r"(?:the\s+)?login\s+(?:failed|did\s+not\s+(?:work|succeed))", sl):
        return {"fact": "event.success", "op": "eq", "value": False}

    # 5. event.type shorthand ("it's a transfer", "it is an MFS cash-out", etc.)
    m_ev_type = re.fullmatch(r"(?:it'?s|it\s+is|the\s+event\s+is)\s+an?\s+(.+)", sl)
    if m_ev_type:
        rhs = m_ev_type.group(1).strip()
        for phrase, ev_type in _EVENT_TYPE_PHRASES:
            if rhs == phrase:
                return {"fact": "event.type", "op": "eq", "value": ev_type}

    # 6. event.rail shorthand ("sent by RTGS", "it's sent over NPSB", "an internal transfer")
    m_rail = re.search(r"\bsent\s+(?:by|over|via)\s+(npsb|beftn|rtgs|internal)\b", sl)
    if m_rail:
        return {"fact": "event.rail", "op": "eq", "value": m_rail.group(1).upper()}

    # 7. event.entry_mode shorthand ("card was used online", "used at a point of sale")
    if re.search(r"\bcard\s+was\s+used\s+online\b", sl):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.search(r"\bcard\s+was\s+used\s+at\s+a\s+point\s+of\s+sale\b|\bat\s+a\s+point\s+of\s+sale\b", sl):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}

    # 8. segment / age_band shorthand ("elderly customer", "customer is aged 60 or more")
    m_seg = re.fullmatch(r"(?:the\s+)?customer\s+is\s+(?:an?\s+)?(student|salaried|business|elderly|expat\s+family|general)(?:\s+customer)?", sl)
    if m_seg:
        return {"fact": "event.customer.segment", "op": "eq", "value": m_seg.group(1).upper().replace(" ", "_")}
    m_age = re.fullmatch(r"(?:the\s+)?customer\s+is\s+aged\s+(18-25|26-35|36-45|46-59|60\+|60\s+or\s+more)", sl)
    if m_age:
        ab = "60+" if "60" in m_age.group(1) else m_age.group(1)
        return {"fact": "event.customer.age_band", "op": "eq", "value": ab}

    # --- Explicit operator leaves ---

    # A. is_missing: "<subject> is missing or null" / "is missing" / "is null"
    m_miss = re.match(r"^(.+?)\s+is\s+(?:missing\s+or\s+null|missing|null)$", s_no_p, re.IGNORECASE)
    if m_miss:
        fact = _identify_fact(m_miss.group(1), parens_all)
        if not fact:
            raise CompilationError(f"Unknown fact in is_missing: {s}")
        return {"fact": fact, "op": "is_missing", "value": None}

    # B. contains_any: "<subject> contains any of these, ignoring case: <list>"
    m_ca = re.match(
        r"^(.+?)\s+contains\s+any\s+of(?:\s+these)?(?:,\s*ignoring\s+case)?\s*:\s*(.+)$",
        s_no_p,
        re.IGNORECASE,
    )
    if m_ca:
        fact = _identify_fact(m_ca.group(1), parens_all)
        if not fact:
            raise CompilationError(f"Unknown fact in contains_any: {s}")
        vals = _parse_value_list(m_ca.group(2), masker, fact_hint=fact)
        return {"fact": fact, "op": "contains_any", "value": vals}

    # C. in / not_in: "<subject> is (one|none) of [these]: <list>"
    m_in = re.match(
        r"^(.+?)\s+is\s+(one|none)\s+of(?:\s+these)?\s*:?\s+(.+)$",
        s_no_p,
        re.IGNORECASE,
    )
    if m_in:
        fact = _identify_fact(m_in.group(1), parens_all)
        if not fact:
            raise CompilationError(f"Unknown fact in in/not_in: {s}")
        op = "in" if m_in.group(2).lower() == "one" else "not_in"
        vals = _parse_value_list(m_in.group(3), masker, fact_hint=fact)
        return {"fact": fact, "op": op, "value": vals}

    # D. neq: "<subject> (is not equal to|is something other than|does not equal) <val>"
    m_neq = re.match(
        r"^(.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal)\s+(.+)$",
        s_no_p,
        re.IGNORECASE,
    )
    if m_neq:
        fact = _identify_fact(m_neq.group(1), parens_all)
        if not fact:
            raise CompilationError(f"Unknown fact in neq: {s}")
        val = _parse_typed_value(m_neq.group(2), masker, fact_hint=fact)
        return {"fact": fact, "op": "neq", "value": val}

    # E. Numeric boundary comparisons (can appear at end OR inline before 'times'/'outgoing payments'/'minutes ago')
    # Careful: match exact §1.7 boundary phrases and exclude '10000' inside feature description like 'at least 10000' in f.dev_big_60m!
    # Wait: in f.dev_big_60m, 'whose amount is at least 10000' is inside the subject description, followed by the outer comparison!
    # So check trailing boundary comparisons FIRST, then inline verb-attached comparisons!

    # E1. Trailing boundary comparisons: "<subject> (is|was)? <boundary>"
    trailing_ops: list[tuple[str, str]] = [
        (r"^(.+?)\s+(?:(?:is|was|are|were)\s+)?(-?\d+)(?:\s*(?:Taka|minutes?|days?|%))?\s+(?:ago\s+)?or\s+more$", "gte"),
        (r"^(.+?)\s+(?:(?:is|was|are|were)\s+)?at\s+least\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|%))?$", "gte"),
        (r"^(.+?)\s+(?:(?:is|was|are|were)\s+)?(-?\d+)(?:\s*(?:Taka|minutes?|days?|%))?\s+(?:ago\s+)?or\s+less$", "lte"),
        (r"^(.+?)\s+(?:(?:is|was|are|were)\s+)?(?:no\s+more\s+than|at\s+most)\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|%))?$", "lte"),
        (r"^(.+?)\s+(?:(?:is|was|are|were)\s+)?(?:more\s+than|greater\s+than)\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|%))?$", "gt"),
        (r"^(.+?)\s+(?:(?:is|was|are|were)\s+)?(?:less\s+than|fewer\s+than)\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|%))?$", "lt"),
    ]
    for pat, op in trailing_ops:
        m_num = re.match(pat, s_no_p, re.IGNORECASE)
        if m_num:
            fact = _identify_fact(m_num.group(1), parens_all)
            if not fact:
                raise CompilationError(f"Unknown fact in {op}: {s}")
            return {"fact": fact, "op": op, "value": int(m_num.group(2))}

    # E2. Inline numeric comparisons (e.g. "sent 1 or more outgoing payments in the 10 minutes",
    # "failed to log in 2 or more times in the 45 minutes", "SIM was swapped 60 minutes ago or less")
    inline_ops: list[tuple[str, str]] = [
        (r"(-?\d+)\s+(?:Taka\s+|minutes?\s+(?:ago\s+)?|days?\s+)?or\s+more(?:\s+times)?", "gte"),
        (r"at\s+least\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|times?))?", "gte"),
        (r"(-?\d+)\s+(?:Taka\s+|minutes?\s+(?:ago\s+)?|days?\s+)?or\s+less(?:\s+times)?", "lte"),
        (r"(?:no\s+more\s+than|at\s+most)\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|times?))?", "lte"),
        (r"(?:more\s+than|greater\s+than)\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|times?))?", "gt"),
        (r"(?:less\s+than|fewer\s+than)\s+(-?\d+)(?:\s*(?:Taka|minutes?|days?|times?))?", "lt"),
    ]
    # Note: scan from the FIRST inline op that is NOT preceded by 'whose amount is' (for f.dev_big_60m / f.small_card_10m)
    for pat, op in inline_ops:
        for m_inl in re.finditer(pat, s_no_p, re.IGNORECASE):
            prefix = s_no_p[: m_inl.start()].lower()
            if re.search(r"whose\s+amount\s+(?:is|was)\s*$", prefix):
                continue
            cleaned_subj = (s_no_p[: m_inl.start()] + " " + s_no_p[m_inl.end() :]).strip()
            fact = _identify_fact(cleaned_subj, parens_all)
            if fact:
                return {"fact": fact, "op": op, "value": int(m_inl.group(1))}

    # F. Equality: try explicit 'is equal to' / 'equals' before 'is' / 'was'
    m_eq = re.match(
        r"^(.+?)\s+(?:is\s+equal\s+to|equals)\s+(.+)$",
        s_no_p,
        re.IGNORECASE,
    ) or re.match(
        r"^(.+?)\s+(?:is|was)\s+(.+)$",
        s_no_p,
        re.IGNORECASE,
    )
    if m_eq:
        fact = _identify_fact(m_eq.group(1), parens_all)
        if not fact:
            raise CompilationError(f"Unknown fact in eq: {s}")
        val = _parse_typed_value(m_eq.group(2), masker, fact_hint=fact)
        return {"fact": fact, "op": "eq", "value": val}

    raise CompilationError(f"Cannot parse leaf condition: {masker.unmask_all(s)}")


def compile_rule(rule_obj: dict[str, Any]) -> CompiledRule:
    """Compile one rule dict {id, priority, enabled, text} into a CompiledRule."""
    if not isinstance(rule_obj, dict):
        raise CompilationError("Rule must be an object")
    rule_id = rule_obj.get("id")
    priority = rule_obj.get("priority")
    enabled = rule_obj.get("enabled")
    text = rule_obj.get("text")

    if not isinstance(rule_id, str) or not rule_id:
        raise CompilationError("Invalid rule id")
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise CompilationError("Invalid rule priority")
    if not isinstance(enabled, bool):
        raise CompilationError("Invalid rule enabled flag")
    if not isinstance(text, str) or not text.strip():
        raise CompilationError("Invalid rule text")

    masker = _Masker(text)
    cond_text, decision, reason, freeze, stop = _extract_outcome_and_stop(masker.masked)
    when_ast = _parse_condition(cond_text, masker)

    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when_ast,
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
    )


def compile_ruleset(ruleset_obj: dict[str, Any]) -> CompiledRuleset:
    """Compile an entire ruleset dict into a CompiledRuleset."""
    if not isinstance(ruleset_obj, dict):
        raise CompilationError("Ruleset must be an object")
    version = ruleset_obj.get("version")
    default = ruleset_obj.get("default")
    raw_rules = ruleset_obj.get("rules")

    if not isinstance(version, str):
        raise CompilationError("Invalid ruleset version")
    if not isinstance(default, dict):
        raise CompilationError("Invalid ruleset default")
    def_dec = default.get("decision")
    def_reason = default.get("reason")
    if def_dec not in DECISIONS or def_reason not in FRAUD_REASONS:
        raise CompilationError("Invalid ruleset default decision or reason")
    if not isinstance(raw_rules, list):
        raise CompilationError("Ruleset rules must be a list")

    compiled: list[CompiledRule] = []
    for r in raw_rules:
        compiled.append(compile_rule(r))

    # Sort enabled rules by priority asc, then id asc (code-point order)
    enabled_sorted = sorted(
        (r for r in compiled if r.enabled),
        key=lambda r: (r.priority, r.id),
    )

    return CompiledRuleset(
        version=version,
        default_decision=def_dec,
        default_reason=def_reason,
        rules=enabled_sorted,
        all_rules=compiled,
    )
