"""Rules shared by both modes: condition, seller, and bad-listing phrases."""
from __future__ import annotations

import html
import re

from .models import Listing

# "No crashes, artifacts or coil whine": a negated list of problems is good news.
_NEG_LIST = re.compile(
    r"\b(no|not|never|without|zero|isn't|aren't|free of|free from|non)[\s\-]+"
    r"(?:(?:any|visible|visual|seen|had|known|signs?|of|a|been|ever|used|for|in|crypto|bitcoin|gpu|crash|crashes|crashing|artifacts?|artifacting|"
    r"issues?|problems?|defects?|coil|whine|noise|overheating|overheats|damage|damaged|cracks?|cracked|broken|dead|bent|pins?|pixels?|or|and|nor|such|as)"
    r"[\s,/]+)*$")
# Sale conditions ("as-is", "for parts", "untested") are only cancelled by a direct "not".
_NEG_TIGHT = re.compile(r"\b(not|never|isn't|aren't)\s+(?:(?:being|sold|listed|is)\s+)?$")
_TIGHT = {"for parts", "parts only", "parts or repair", "parts/repair", "for repair", "needs repair", "as-is", "untested", "not tested", "incomplete"}
_CONDITIONAL = re.compile(r"\b(if|when|upon|in case|should|unless|in the event|whether)\b")
_POLICY = re.compile(r"\b(refund\w*|returns?|returned|shipp\w+|in transit|warrant\w+|claims?|exchange\w*|replace\w*|message us|contact us|restocking|"
                     r"guarantee\w*|buyers?|carrier|policy|report\w*|deliver\w*|shipments?|lost|arrival|doa|resolution process|units|never|on arrival|normal use|neglect|abuse|misuse)\b")
_SOLD_AS = re.compile(r"\b(sold|selling|sale is|listed|sell|item is|card is|this is)\b[^.]{0,25}$")
_AFTER_OK = {
    "no display": r"\s*(?:ports?|issues?|problems?|defects?|,?\s*(?:keyboard|mouse|monitor)|\s+or\b|\s+included)",
    "for parts": r"\s+(?:and|&)\s+(?:accessories|more|upgrades)",
    "no power": r"\s*(?:issues?|problems?|cords?|cables?|adapters?|suppl)",
    "no signal": r"\s*(?:issues?|problems?|loss)",
    "damaged": r"\s+(?:box|packag\w+|retail box)",
    "artifact": r"\s*-?\s*free", "artifacts": r"\s*-?\s*free",
    "dead": r"\s+(?:pixels? free|silent|quiet)",
    "broken": r"\s+(?:seal|box|in\b)",
    "incomplete": r"\s+(?:orders?|payments?)",
}
_NO_GPU = re.compile(
    r"(?:\b(?:gpu|graphics? cards?|video cards?)|\b(?:rtx|gtx|rx)\s*\d{4}(?:\s*(?:ti|super|xtx?|gre))*(?:\s+(?:gpu|graphics? card))?)\s*(?:is\s+|are\s+)?"
    r"(?:not\s+(?:be\s+)?incl\w*|sold separately|removed|excluded|missing)"
    r"|\b(?:does not include|doesn't include|doesnt include|without|minus|lacks?|missing|needs|requires)\s+(?:a\s+|the\s+|any\s+|your own\s+)?"
    r"(?:dedicated\s+)?(?:gpu|graphics? cards?|video cards?|(?:rtx|rx)\s*\d{4})"
    r"|\b(?:ready for|compatible with|supports?|fits)\s+(?:up to\s+)?(?:a\s+|an\s+)?(?:nvidia\s+|amd\s+|geforce\s+|radeon\s+)*(?:rtx|rx)\s*\d{4}"
    r"|\b(?:rtx|rx)\s*\d{4}(?:\s*(?:ti|super|xtx?))*\s*-?\s*(?:ready(?!\s+(?:to|for|2))|compatible|capable)\b")


_NO_GPU_DESC = re.compile(
    r"\b(?:gpu|graphics? card|video card)\s*(?:is\s+|has been\s+|was\s+)?(?:not\s+incl\w*|sold separately|removed|excluded)"
    r"|\bdoes(?:n't| not) (?:include|come with)\s+(?:a\s+|any\s+)?(?:gpu|graphics? card|video card)|\bneeds (?:a\s+)?(?:gpu|graphics? card|video card)\b")


def clean_text(s: str | None) -> str:
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s or "")
    s = re.sub(r"(?i)<(br|/p|/li|/div|/tr|/td|/h\d)[^>]*>", "\n", s)
    return html.unescape(re.sub(r"<[^>]+>", " ", s))


def _norm(s: str) -> str:
    return s.lower().replace("’", "'").replace("–", "-").replace("—", "-")


def _has(chunk: str, phrase: str) -> bool:
    p = phrase.lower()
    if p == "as-is":
        pat = r"as[\s\-]+is"
    else:
        pat = r"[\s\-]+".join(re.escape(w) for w in re.split(r"[\s\-]+", p))
    for m in re.finditer(rf"(?<![a-z]){pat}s?(?![a-z])", chunk):
        before, after = chunk[:m.start()], chunk[m.end():]
        if p in ("damaged", "broken", "dead", "cracked") and re.search(r"\b(box|packag\w+|carton|sleeve)\b[^.]{0,25}$", before):
            continue                          # only the packaging
        if p == "not tested" and re.search(r"\b(resolutions?|overclock\w*|games?|windows|linux|wi-?fi|bluetooth)\b", before):
            continue
        if p.startswith("artifact") and re.search(r"\b(test\w*|check\w*|inspect\w*)\s+for\s+(?:\w+\s+){0,3}$", before):
            continue
        ok = _AFTER_OK.get(p)
        if ok and re.match(ok, after):
            continue
        if p == "as-is" and re.match(r"\s+(?:pictured|shown|described|seen)", after):
            continue
        if (_NEG_TIGHT if p in _TIGHT else _NEG_LIST).search(before):
            continue
        return True
    return False


def find_phrase(text: str, phrases: list[str]) -> str | None:
    """First banned phrase in a short text (title, option, condition note)."""
    t = re.sub(r"\s+", " ", _norm(text))
    return next((p for p in phrases if _has(t, p)), None)


def find_in_description(text: str, strong: list[str], weak: list[str]) -> str | None:
    """Descriptions carry return policies and advice, so only statements about this item count."""
    for c in re.split(r"[.!?;•|\n\r]+(?:\s|$)|[\n\r•|]+", _norm(text)):
        c = re.sub(r"\s+", " ", c).strip()
        if not c:
            continue
        conditional = bool(_CONDITIONAL.search(c))
        for p in strong:
            if _has(c, p) and not (re.search(r"\bunless\b", c) or conditional and not _SOLD_AS.search(c[:c.find(p.split("-")[0].split()[0])])):
                return p
        if conditional or _POLICY.search(c):
            continue
        for p in weak:
            if _has(c, p):
                return p
    return None


def mining_problem(text: str) -> bool:
    t = _norm(text)
    if re.search(r"used for mining\s*[:\-]?\s*no\b|non[\s\-]mining|no mining", t):
        return False
    for m in re.finditer(r"\b(mining|mined|ex[\s\-]miner)\b", t):
        if _NEG_LIST.search(t[:m.start()]):
            continue
        if not re.search(r"\b(tested|cleaned)\b", t):
            return True
    return False


def allowed_conditions(cfg: dict, plain_used: bool | None = None) -> list[str]:
    ids = [str(x) for x in cfg["conditions"]["allowed_ids"]]
    if plain_used is None:
        plain_used = cfg["conditions"]["include_plain_used"]
    return ids + (["3000"] if plain_used else [])


def seller_ok(l: Listing, cfg: dict) -> bool:
    r = cfg["seller"]
    return ((l.seller_feedback_pct or 0) >= r["min_feedback_pct"]
            and (l.seller_feedback_count or 0) >= r["min_ratings"])


def missing_gpu(text: str) -> bool:
    return bool(_NO_GPU.search(re.sub(r"\s+", " ", _norm(text))))


def bad_text(l: Listing, cfg: dict, detail: dict | None = None) -> str | None:
    """Reason to reject based on title / option / condition notes / description."""
    ph, pre = cfg["reject_phrases"], l.category == "prebuilt"
    head = ph["strong"] + ph["weak"] + ph["title_only"]
    gone = list(ph["prebuilt"]) if pre else []
    if pre and re.search(r"\bssd\b|nvme|m\.2", l.title, re.I):
        gone = [p for p in gone if p != "no hard drive"]        # "1TB NVMe, no hard drive" is complete
    titles = head + gone + (ph["prebuilt_title_only"] if pre else [])
    title = f"{l.title}. {l.option}"
    hit = find_phrase(title, titles)
    if hit:
        return hit
    if re.search(r"\(read\)|\*+\s*read\b|(?<!b/s )(?<!bps )(?<!speed )\bread\s*[!*]*\s*$", l.title, re.I):
        return "read"
    if pre and missing_gpu(title):
        return "GPU not included"
    if l.condition_id == "1000" and re.search(r"\b(refurb\w*|pre-?owned|used (?:item|condition))\b", l.title, re.I) and not pre:
        return "listed as new but the title says otherwise"
    texts = [l.title]
    if detail:
        cond = clean_text(detail.get("conditionDescription"))
        hit = find_phrase(cond, ph["strong"] + ph["weak"] + gone)
        if hit:
            return hit
        if pre and missing_gpu(cond):
            return "GPU not included"
        desc = clean_text(detail.get("shortDescription")) + "\n" + clean_text(detail.get("description"))
        if pre and not l.option and _NO_GPU_DESC.search(re.sub(r"\s+", " ", _norm(desc))):
            return "GPU not included"
        if pre and re.search(r"\bssd\b|nvme|m\.2", desc, re.I):
            gone = [p for p in gone if p != "no hard drive"]
        # A configurable listing's description covers every option, including "no GPU" ones.
        hit = find_in_description(desc, ph["strong"] + ([] if l.option else gone), ph["weak"])
        if hit:
            return hit
        texts += [cond, desc]
    return "mining" if l.category == "gpu" and mining_problem("\n".join(texts)) else None


def says_used(detail: dict | None) -> bool:
    """A listing sold as New whose own text says it is used or refurbished."""
    t = _norm(clean_text((detail or {}).get("description")) + " " + clean_text((detail or {}).get("conditionDescription")))
    return bool(re.search(r"\bthis item is used\b|\bitem is (?:pre-?owned|refurbished)\b|\bused item disclaimer\b|"
                          r"\bpulled from\b|\b(?:has been|was) refurbished\b", t))
