"""DOI-matching filer for hand-downloaded PDFs — ported from v1 manual_fetch.py batch mode.

Identifies each new PDF in ~/Downloads by the DOI embedded in its own bytes,
intersected with the still-pending DOIs (reference DOIs are ignored); ties break on the
metadata region, then frequency; then a DOI/PII in the download filename; else the file
is reported unmatched rather than guessed. Validated at 0 misfiles in v1.
"""

import os
import re
import shutil
import time

from .oa import is_pdf

PARTIAL_EXT = (".crdownload", ".part", ".tmp", ".download")
DOI_RE = re.compile(rb"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")
FNAME_DOI_RE = re.compile(r"10\.\d{4,9}[/_][-._;()/:A-Za-z0-9]+")
PII_RE = re.compile(r"S[0-9]{16}[0-9X]")


def norm_doi(d):
    return re.split(r"[<>\"'\\ ]", (d or "").strip().lower().rstrip(".)"))[0]


def dois_in(blob):
    return [norm_doi(m.group().decode("latin-1")) for m in DOI_RE.finditer(blob)]


def match_pdf(path, filename, pending):
    """pending: [{pmid, doi, doi_suffix, pii}] → (pmid, reason) or (None, reason)."""
    try:
        with open(path, "rb") as f:
            blob = f.read()
    except OSError as e:
        return None, f"unreadable ({e})"
    if not is_pdf(blob):
        return None, "not a PDF"
    pend_by_doi = {a["doi"]: a for a in pending if a.get("doi")}
    all_dois = dois_in(blob)
    meta = set(dois_in(blob[:150000]))
    hits = [d for d in dict.fromkeys(all_dois) if d in pend_by_doi]
    if len(hits) == 1:
        return pend_by_doi[hits[0]]["pmid"], "doi-in-file"
    if len(hits) > 1:
        mh = [d for d in hits if d in meta]
        if len(mh) == 1:
            return pend_by_doi[mh[0]]["pmid"], "doi-in-file:metadata-tiebreak"
        freq = {d: all_dois.count(d) for d in hits}
        top = max(freq.values())
        win = [d for d, c in freq.items() if c == top]
        if len(win) == 1:
            return pend_by_doi[win[0]]["pmid"], "doi-in-file:frequency-tiebreak"
        return None, f"ambiguous ({len(hits)} pending DOIs)"
    fdoi = None
    m = FNAME_DOI_RE.search(filename or "")
    if m:
        fdoi = norm_doi(re.sub(r"\.pdf$", "", m.group(), flags=re.I).replace("_", "/", 1))
    fsuffix = fdoi.split("/", 1)[1] if fdoi and "/" in fdoi else None
    mp = PII_RE.search((filename or "").replace("-", "").replace(".", ""))
    fpii = mp.group() if mp else None
    cands = []
    for a in pending:
        if fdoi and a.get("doi") == fdoi:
            cands.append(a)
        elif fsuffix and a.get("doi_suffix") == fsuffix:
            cands.append(a)
        elif fpii and a.get("pii") and a["pii"] == fpii:
            cands.append(a)
    if len({a["pmid"] for a in cands}) == 1:
        return cands[0]["pmid"], "filename-id"
    if not all_dois:
        return None, "no DOI in file, no filename id"
    return None, "unmatched"


# ------------------------------------------------------------------ ~/Downloads watching

def list_pdfs(downloads):
    try:
        names = os.listdir(downloads)
    except OSError:
        return []
    return [n for n in names if n.lower().endswith(".pdf")]


def _is_partial(downloads, pdf_name):
    stem = os.path.splitext(pdf_name)[0]
    for ext in PARTIAL_EXT:
        if os.path.exists(os.path.join(downloads, pdf_name + ext)) or os.path.exists(os.path.join(downloads, stem + ext)):
            return True
    return False


def stable_valid_pdf(path):
    try:
        s1 = os.path.getsize(path)
    except OSError:
        return False
    time.sleep(0.2)
    try:
        s2 = os.path.getsize(path)
    except OSError:
        return False
    if s1 != s2 or s2 == 0:
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(2048)
    except OSError:
        return False
    return is_pdf(head)


def ready_pdfs(downloads, seen):
    out = []
    for name in list_pdfs(downloads):
        if name in seen or _is_partial(downloads, name):
            continue
        full = os.path.join(downloads, name)
        if stable_valid_pdf(full):
            out.append((name, full))
    return out


def file_into_targets(src_path, targets):
    """Move the PDF into the first target (folder, filename), copy into the rest.
    Returns the list of destination paths written."""
    written = []
    first_dest = None
    for folder, filename in targets:
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, filename)
        if os.path.exists(dest):
            if first_dest is None:
                first_dest = dest
            continue
        if first_dest is None:
            shutil.move(src_path, dest)
            first_dest = dest
        else:
            shutil.copy2(first_dest, dest)
        written.append(dest)
    return written
