"""Read Directory.xlsx with the standard library only.

An .xlsx file is a zip of XML parts. We read the workbook part for sheet names, the
relationships part to map each sheet to its XML file, the shared-strings table, and
each sheet's ``<sheetData>``. Cells are placed by their ``r="C7"`` reference, so empty
cells that Excel omits from the XML do not shift later columns.

Topics are rows of the three domain sheets, read tolerantly by header name.
"""

import hashlib
import re
import zipfile
import xml.etree.ElementTree as ET

from .config import DOMAINS
from .naming import is_folder_safe, norm, topic_key

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"

FIELDS = ("domain", "category_folder", "category_syllabus", "item", "aliases", "lo_codes", "notes")
REQUIRED_HEADERS = ("category_folder", "item")

_CELL_RE = re.compile(r"^([A-Z]+)(\d+)$")


class WorkbookError(RuntimeError):
    pass


def _col_index(letters):
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n - 1


def _cell_text(cell, shared):
    t = cell.get("t")
    if t == "inlineStr":
        node = cell.find(f"{{{NS_MAIN}}}is")
        return "".join(x.text or "" for x in node.iter(f"{{{NS_MAIN}}}t")) if node is not None else ""
    v = cell.find(f"{{{NS_MAIN}}}v")
    if v is None or v.text is None:
        return ""
    if t == "s":
        try:
            return shared[int(v.text)]
        except (ValueError, IndexError):
            return ""
    if t == "b":
        return "TRUE" if v.text.strip() == "1" else "FALSE"
    txt = v.text
    # Plain numbers: keep integers tidy ("12.0" → "12")
    if re.fullmatch(r"-?\d+\.0+", txt):
        txt = txt.split(".")[0]
    return txt


def read_workbook(path):
    """Return {sheet_name: [[cell, cell, ...], ...]} — rows as lists, empty cells ''."""
    try:
        z = zipfile.ZipFile(str(path))
    except (OSError, zipfile.BadZipFile) as e:
        raise WorkbookError(f"cannot open workbook {path}: {e}")
    with z:
        names = set(z.namelist())
        if "xl/workbook.xml" not in names:
            raise WorkbookError(f"{path} is not an .xlsx workbook (no xl/workbook.xml)")
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        relmap = {r.get("Id"): r.get("Target") for r in rels.iter(f"{{{NS_PKG}}}Relationship")}
        shared = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in sst.iter(f"{{{NS_MAIN}}}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS_MAIN}}}t")))
        sheets = {}
        sheets_node = wb.find(f"{{{NS_MAIN}}}sheets")
        if sheets_node is None:
            raise WorkbookError("workbook has no sheets")
        for s in sheets_node:
            rid = s.get(f"{{{NS_REL}}}id")
            target = relmap.get(rid, "")
            part = target[1:] if target.startswith("/") else "xl/" + target
            if part not in names:
                continue
            sheet_xml = ET.fromstring(z.read(part))
            rows = []
            for row in sheet_xml.iter(f"{{{NS_MAIN}}}row"):
                cells = {}
                for c in row.findall(f"{{{NS_MAIN}}}c"):
                    ref = c.get("r") or ""
                    m = _CELL_RE.match(ref)
                    idx = _col_index(m.group(1)) if m else len(cells)
                    cells[idx] = _cell_text(c, shared)
                width = (max(cells) + 1) if cells else 0
                rows.append([cells.get(i, "") for i in range(width)])
            sheets[s.get("name")] = rows
    return sheets


def _find_header(rows):
    """Index of the header row and {field: column index}; tolerant of leading blank rows."""
    for i, row in enumerate(rows[:20]):
        lowered = [str(c).strip().lower() for c in row]
        if all(h in lowered for h in REQUIRED_HEADERS):
            return i, {name: lowered.index(name) for name in lowered if name}
    raise WorkbookError("no header row containing 'category_folder' and 'item' found")


def _get(row, cols, field):
    idx = cols.get(field)
    if idx is None or idx >= len(row):
        return ""
    return str(row[idx]).strip()


def load_topics(config, workbook_path=None):
    """Return (topics, problems). Each topic is a dict:

    domain, category, category_syllabus, item, aliases (list), lo_codes, notes,
    sheet, row (1-based Excel row), key.
    """
    path = workbook_path or config.workbook
    sheets = read_workbook(path)
    sheet_to_domain = {v: k for k, v in config.sheets.items()}
    topics, problems = [], []
    seen_keys = {}
    for sheet_name, domain in sheet_to_domain.items():
        rows = sheets.get(sheet_name)
        if rows is None:
            problems.append(f"sheet {sheet_name!r} (domain {domain}) not found in workbook")
            continue
        try:
            header_idx, cols = _find_header(rows)
        except WorkbookError as e:
            problems.append(f"sheet {sheet_name!r}: {e}")
            continue
        for r_i, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
            item = _get(row, cols, "item")
            category = _get(row, cols, "category_folder")
            if not item and not category:
                continue  # blank row
            row_domain = _get(row, cols, "domain").lower()
            if row_domain and row_domain != domain:
                problems.append(f"{sheet_name}!row {r_i}: domain column says {row_domain!r}, "
                                f"sheet is {domain}; using {domain}")
            if not item:
                problems.append(f"{sheet_name}!row {r_i}: empty item (category {category!r})")
                continue
            if not category:
                problems.append(f"{sheet_name}!row {r_i}: item {item!r} has no category_folder")
                continue
            if not is_folder_safe(category) or not is_folder_safe(item):
                problems.append(f"{sheet_name}!row {r_i}: not folder-safe: {category!r} / {item!r}")
                continue
            aliases = [a.strip() for a in re.split(r"\s*\|\s*", _get(row, cols, "aliases")) if a.strip()]
            key = topic_key(domain, category, item)
            if key in seen_keys:
                problems.append(f"{sheet_name}!row {r_i}: duplicate of row {seen_keys[key]} ({item!r})")
                continue
            seen_keys[key] = r_i
            topics.append({
                "domain": domain,
                "category": category,
                "category_syllabus": _get(row, cols, "category_syllabus"),
                "item": item,
                "aliases": aliases,
                "lo_codes": _get(row, cols, "lo_codes"),
                "notes": _get(row, cols, "notes"),
                "sheet": sheet_name,
                "row": r_i,
                "key": key,
            })
    return topics, problems


def workbook_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def categories(topics, domain):
    seen = []
    for t in topics:
        if t["domain"] == domain and t["category"] not in seen:
            seen.append(t["category"])
    return seen


def lookup(topics, domain, name):
    """Topics in `domain` whose item or an alias normalises to `name`."""
    n = norm(name)
    out = []
    for t in topics:
        if t["domain"] != domain:
            continue
        if norm(t["item"]) == n or any(norm(a) == n for a in t["aliases"]):
            out.append(t)
    return out


def to_csv_rows(topics):
    """Rows in the legacy anzca-taxonomy-concise.csv column order."""
    rows = []
    for t in topics:
        rows.append([t["domain"], t["category"], t["category_syllabus"], t["item"],
                     "|".join(t["aliases"]), t["lo_codes"], t["notes"]])
    return rows


__all__ = ["DOMAINS", "FIELDS", "WorkbookError", "read_workbook", "load_topics",
           "workbook_hash", "categories", "lookup", "to_csv_rows"]
