"""Join page-break chains (.c1, .c2, ...) before upload.

BG marks a highlight that runs over a page or column break by splitting it into
pieces whose comments carry .c1, .c2, .c3 ... Readwise can join such pieces itself,
but it appends a piece every time that piece arrives, so re-sent chains pile up
repeated text. Instead, the whole chain is joined here and sent once, as a single
highlight under the .c1 annotation's key.

Rules (pieces taken in annotationSortIndex order within one attachment):
- a .c1 starts a chain; each later piece marked .cN (N >= 2) joins it until the next .c1,
  a repeated number, or a gap of more than MAX_GAP_PAGES pages; the chain's pieces are then
  ordered by N (so table columns continued on the next page fall into place); unmarked
  annotations in between stay separate highlights;
- a .cN with no open chain (no .c1 before it) is sent on its own, marker removed;
- text is joined with " ... " (Readwise's own separator); comments are joined line by
  line with the .cN markers removed and repeated lines dropped; tags are merged;
  dateModified is the latest of the pieces.
"""

import copy
import re

MARK = re.compile(r"(?<![\w.])\.c(\d+)\b")


def chain_number(annot: dict) -> int | None:
    m = MARK.findall(annot["data"].get("annotationComment") or "")
    return int(m[0]) if m else None


def strip_marks(comment: str | None) -> list[str]:
    out = []
    for line in (comment or "").splitlines():
        line = MARK.sub("", line).strip()
        if line:
            out.append(line)
    return out


MAX_GAP_PAGES = 2  # a chain piece more than this many pages after the previous one starts no chain


def _page(annot: dict) -> int:
    try:
        return int((annot["data"].get("annotationSortIndex") or "0").split("|")[0])
    except ValueError:
        return 0


def build_chains(annots: list[dict]) -> list[list[dict]]:
    """Group one attachment's annotations (any order) into chains of 2+ pieces.

    Pieces are read in page order: a .c1 opens a chain, and each later marked piece joins it
    until the next .c1, a number the chain already has, or a gap of more than MAX_GAP_PAGES
    pages. Within a chain the pieces are then put in order of their .cN number, so a table
    column that continues on the next page (.c6 on p. 33 after .c7 on p. 32) lands in place.
    """
    annots = sorted(annots, key=lambda a: a["data"].get("annotationSortIndex") or "")
    chains: list[list[dict]] = []
    current: list[dict] | None = None
    used: set[int] = set()
    last_page = 0

    def close() -> None:
        if current and len(current) > 1:
            chains.append(sorted(current, key=chain_number))

    for a in annots:
        n = chain_number(a)
        if n is None:
            continue
        if n == 1:
            close()
            current, used, last_page = [a], {1}, _page(a)
        elif current and n not in used and _page(a) - last_page <= MAX_GAP_PAGES:
            current.append(a)
            used.add(n)
            last_page = _page(a)
        else:
            close()
            current, used = None, set()
    close()
    return chains


def join_chain(pieces: list[dict]) -> dict:
    """Return one raw annotation standing for the whole chain (based on the .c1 piece)."""
    first = copy.deepcopy(pieces[0])
    d = first["data"]
    d["annotationText"] = " ... ".join((p["data"].get("annotationText") or "").strip() for p in pieces)
    lines = []
    for p in pieces:
        for line in strip_marks(p["data"].get("annotationComment")):
            if line not in lines:
                lines.append(line)
    d["annotationComment"] = "\n".join(lines)
    seen, tags = set(), []
    for p in pieces:
        for t in p["data"].get("tags") or []:
            if t["tag"] not in seen:
                seen.add(t["tag"])
                tags.append(t)
    d["tags"] = tags
    d["dateModified"] = max(p["data"].get("dateModified") or "" for p in pieces)
    d["version"] = max(p["data"].get("version") or 0 for p in pieces)
    d["chainKeys"] = [p["data"]["key"] for p in pieces]
    return first


def join_chains(zot, annots: list[dict]) -> list[dict]:
    """Replace chain pieces in a list of raw annotations with whole joined chains.

    For every attachment with a marked piece in `annots`, all of that attachment's
    annotations are fetched, so a chain is complete even if only one piece changed.
    """
    attachments = {
        a["data"]["parentItem"]
        for a in annots
        if a["data"].get("itemType") == "annotation" and chain_number(a) is not None
    }
    if not attachments:
        return annots
    chains: list[tuple[dict, set[str]]] = []  # (joined chain, keys of its pieces)
    pieces: set[str] = set()  # every key that belongs to a chain
    lone: set[str] = set()  # marked annotations outside any chain
    for att in attachments:
        siblings = [
            s
            for s in zot.everything(zot.children(att, itemType="annotation"))
            if not s["data"].get("deleted")
        ]
        for ch in build_chains(siblings):
            keys = {p["data"]["key"] for p in ch}
            chains.append((join_chain(ch), keys))
            pieces |= keys
        lone |= {
            s["data"]["key"]
            for s in siblings
            if chain_number(s) is not None and s["data"]["key"] not in pieces
        }
    fetched = {a["data"]["key"] for a in annots}
    out = []
    for a in annots:
        k = a["data"]["key"]
        if k in pieces:
            continue  # replaced by its joined chain below
        if k in lone:
            a = copy.deepcopy(a)
            a["data"]["annotationComment"] = "\n".join(strip_marks(a["data"].get("annotationComment")))
        out.append(a)
    sent = [joined for joined, keys in chains if keys & fetched]
    out.extend(sent)
    if sent:
        print(f"ZOTERO: joined {len(sent)} page-break chain(s) into single highlights.")
    return out
