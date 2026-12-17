"""Names: normalisation keys, folder-safe strings, canonical PDF filenames.

`norm` and `folder_safe` mirror the workspace's scripts/sync_taxonomy.py so a topic
keys identically here and there. `build_filename` / `_sanitize_component` /
`unique_path` are ported from the v1 resolve_openaccess.py — the resolver was the
single source of truth for filenames and this module now is.
"""

import os
import re

SMALL_WORDS = {"of", "and", "for", "the", "in", "to", "under", "with", "a", "an",
               "after", "from", "or", "by", "during", "as", "at", "e.g.", "incl."}


def norm(text):
    """Normalised form for matching names: lowercase, '&'→'and', parentheticals dropped."""
    text = (text or "").lower().replace("&", "and")
    text = re.sub(r"\(.*?\)", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def folder_safe(text):
    """A string usable as a folder name: no '/', tidy dashes/spaces."""
    text = (text or "").replace(" — ", " - ").replace("—", "-")
    text = re.sub(r"\s*/\s*", " & ", text)
    text = re.sub(r"- &", "- and", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text


def is_folder_safe(text):
    return bool(text) and "/" not in text and text == text.strip() and text not in (".", "..")


def title_case(text):
    words = (text or "").split()
    out = []
    for i, w in enumerate(words):
        if i > 0 and w.lower() in SMALL_WORDS:
            out.append(w.lower())
        elif w and w[0].isalpha():
            out.append(w[0].upper() + w[1:])
        else:
            out.append(w)
    return " ".join(out)


def topic_key(domain, category, item):
    return f"{domain}|{norm(category)}|{norm(item)}"


def slug(text, maxlen=60):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:maxlen].rstrip("-")


# ---------------------------------------------------------------- filenames

def _sanitize_component(text, maxlen=None):
    text = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")
    if maxlen and len(text) > maxlen:
        cut = text[:maxlen]
        if "-" in cut:
            cut = cut.rsplit("-", 1)[0]
        text = cut
    return text


def journal_abbrev(journal, abbrev_map):
    """Compact journal token for filenames. `abbrev_map` maps lowercase NLM → token."""
    key = (journal or "").lower().strip().rstrip(".")
    if key in abbrev_map:
        return abbrev_map[key]
    words = re.split(r"[\s.]+", journal or "")
    compact = "".join(w[:1].upper() + w[1:] for w in words if w)
    return _sanitize_component(compact, 24) or "Journal"


def build_filename(rec, abbrev_map):
    """{Year}_{FirstAuthorSurname}_{JournalAbbrev}_{ShortTitle}.pdf"""
    year = (rec.get("year") or "n.d.").strip()
    surname = _sanitize_component((rec.get("first_author") or "Anon").split()[0], 24) or "Anon"
    jabbr = journal_abbrev(rec.get("journal"), abbrev_map)
    short = _sanitize_component(rec.get("title") or "Untitled", 60) or "Untitled"
    return f"{year}_{surname}_{jabbr}_{short}.pdf"


def unique_path(out_dir, filename):
    path = os.path.join(out_dir, filename)
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(filename)
    n = 2
    while os.path.exists(os.path.join(out_dir, f"{stem}-{n}{ext}")):
        n += 1
    return os.path.join(out_dir, f"{stem}-{n}{ext}")


def abbrev_map_from_config(journals_cfg):
    """Lowercase NLM abbreviation → filename token, from config/journals.json."""
    out = {}
    for tier_list in (journals_cfg.get("tiers") or {}).values():
        for j in tier_list:
            if j.get("nlm") and j.get("abbrev"):
                out[j["nlm"].lower().strip().rstrip(".")] = j["abbrev"]
    for k, v in (journals_cfg.get("extra_abbreviations") or {}).items():
        out[k.lower().strip().rstrip(".")] = v
    return out
