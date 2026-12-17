"""Test helpers: write a minimal .xlsx (inline strings) and build an isolated Config."""

import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from pipeline.config import Config, REPO_ROOT


def _col_letters(idx):
    s = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def write_xlsx(path, sheets):
    """sheets: {name: [[cell, ...], ...]} — strings only; '' cells are omitted like Excel does."""
    names = list(sheets)
    wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    parts = {}
    for i, name in enumerate(names, start=1):
        wb.append(f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>')
        rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                    f'relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
        rows_xml = []
        for r_i, row in enumerate(sheets[name], start=1):
            cells = []
            for c_i, val in enumerate(row):
                if val == "" or val is None:
                    continue
                ref = f"{_col_letters(c_i)}{r_i}"
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>')
            rows_xml.append(f'<row r="{r_i}">{"".join(cells)}</row>')
        parts[f"xl/worksheets/sheet{i}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(rows_xml)}</sheetData></worksheet>')
    wb.append("</sheets></workbook>")
    rels.append("</Relationships>")
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                     + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                               for i in range(1, len(names) + 1))
                     + '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                 '</Relationships>')
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        for part, xml in parts.items():
            z.writestr(part, xml)
    return path


HEADER = ["domain", "category_folder", "category_syllabus", "item", "aliases", "lo_codes", "notes"]


def sample_sheets():
    return {
        "Medical Conditions": [
            HEADER,
            ["conditions", "Cardiac", "Cardiac / Cardiovascular", "Aortic Stenosis", "AS", "BT_PO 1.5", ""],
            ["conditions", "Cardiac", "Cardiac / Cardiovascular", "Left Heart Failure", "Congestive Cardiac Failure", "", ""],
            ["conditions", "Respiratory", "Respiratory", "Asthma", "", "", ""],
        ],
        "Procedures": [
            [],  # leading blank row: header detection must tolerate it
            HEADER,
            ["procedures", "Cardiac Surgery", "3.1", "Coronary Artery Bypass Grafting", "CABG", "", ""],
        ],
        "Complications": [
            HEADER,
            ["complications", "Crisis", "A.", "Cardiac Arrest", "", "", ""],
            ["complications", "Drug & Allergy", "F.", "Anaphylaxis", "Perioperative Anaphylaxis", "", ""],
        ],
    }


class TempWorkspace:
    """Isolated repo dirs + a fake Resources root + a workbook, torn down on exit."""

    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pipeline-test-"))
        self.resources = self.dir / "Resources"
        (self.resources / "Medical Research").mkdir(parents=True)
        self.workbook = self.dir / "Directory.xlsx"
        write_xlsx(self.workbook, sample_sheets())
        raw = json.loads((REPO_ROOT / "config" / "pipeline.json").read_text(encoding="utf-8"))
        raw["resources_root"] = str(self.resources)
        raw["workbook"] = str(self.workbook)
        raw["taxonomy_csv_export"] = str(self.dir / "taxonomy.csv")
        raw["moves_log"] = str(self.dir / "moves.log")
        cfg_path = self.dir / "pipeline.json"
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        self.config = Config(raw, cfg_path)
        self.config.state_dir = self.dir / "state"
        self.config.runs_dir = self.dir / "runs"
        self.config.reviews_dir = self.dir / "reviews"
        return self

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)
        return False
