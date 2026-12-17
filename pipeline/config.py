"""Pipeline configuration: config/pipeline.json + config/journals.json, resolved paths.

Relative paths in pipeline.json are resolved against the repo root (the parent of the
``pipeline`` package). Environment overrides:

    RESEARCH_PIPELINE_CONFIG   path to an alternative pipeline.json
    RESOURCES_ROOT             overrides "resources_root"
    RESEARCH_WORKBOOK          overrides "workbook"
"""

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config" / "pipeline.json"
DOMAINS = ("conditions", "procedures", "complications")


class ConfigError(RuntimeError):
    pass


def _resolve(base, value):
    p = Path(os.path.expanduser(str(value)))
    if not p.is_absolute():
        p = (base / p)
    return p.resolve()


class Config:
    """Resolved pipeline configuration (read-only after construction)."""

    def __init__(self, raw, config_path):
        self.raw = raw
        self.config_path = Path(config_path)
        self.repo_root = REPO_ROOT
        self.config_dir = self.repo_root / "config"
        self.state_dir = self.repo_root / "state"
        self.runs_dir = self.repo_root / "runs"
        self.reviews_dir = self.repo_root / "reviews"

        self.resources_root = _resolve(
            self.repo_root, os.environ.get("RESOURCES_ROOT") or raw["resources_root"])
        self.workbook = _resolve(
            self.repo_root, os.environ.get("RESEARCH_WORKBOOK") or raw["workbook"])
        self.sheets = dict(raw["sheets"])
        self.domain_folders = dict(raw["domain_folders"])
        self.domain_nouns = dict(raw.get("domain_nouns", {}))
        self.domain_priority = list(raw.get("domain_priority", list(DOMAINS)))
        self.library_subdir = raw.get("library_subdir", "Medical Research")
        self.email = raw.get("email", "")
        self.libkey_library_id = str(raw.get("libkey_library_id", ""))
        self.library_access = dict(raw.get("library_access", {}))
        self.env = dict(raw.get("env", {}))
        self.defaults = dict(raw.get("defaults", {}))
        from .preselect import merged_config
        self.preselect = merged_config(raw.get("preselect", {}))
        self.anzca = dict(raw.get("anzca", {}))
        # Tier C collections (college + society documents in Resources); an older config
        # with only an `anzca` block still yields the ANZCA collection.
        cols = (raw.get("tierc") or {}).get("collections")
        if not cols:
            cols = [dict(self.anzca, key="anzca", label="ANZCA", cite_as="ANZCA")]
        self.tierc_collections = [dict(c) for c in cols if isinstance(c, dict) and c.get("key")]
        for c in self.tierc_collections:
            c.setdefault("label", c["key"].upper())
            c.setdefault("cite_as", c["label"])
            c.setdefault("source_subdir", c["label"])
            c.setdefault("extracted_subdir", "extracted/" + c["source_subdir"])
            c.setdefault("exclude_subfolders", [])
            c.setdefault("exclude_filename_patterns", [])
        self.taxonomy_csv_export = _resolve(
            self.repo_root, raw.get("taxonomy_csv_export", "../anzca-taxonomy-concise.csv"))
        self.moves_log = _resolve(self.repo_root, raw.get("moves_log", "../taxonomy_moves.log"))

        for d in DOMAINS:
            if d not in self.sheets or d not in self.domain_folders:
                raise ConfigError(f"pipeline.json: missing sheet/folder mapping for domain {d!r}")

        journals_path = self.config_dir / "journals.json"
        with journals_path.open(encoding="utf-8") as fh:
            self.journals = json.load(fh)

    # ---- derived paths -------------------------------------------------
    @property
    def library_root(self):
        return self.resources_root / self.library_subdir

    def domain_root(self, domain):
        return self.library_root / self.domain_folders[domain]

    def item_folder_rel(self, domain, category, item):
        """Resources-relative folder for a topic, e.g. 'Medical Research/Cardiac/…'."""
        return f"{self.library_subdir}/{self.domain_folders[domain]}/{category}/{item}"

    def item_folder(self, domain, category, item):
        return self.resources_root / self.item_folder_rel(domain, category, item)

    def run_dir(self, domain, category, item):
        return self.runs_dir / domain / category / item

    def review_path(self, domain, category, item):
        return self.reviews_dir / domain / category / f"{item}.md"

    def noun(self, domain):
        return self.domain_nouns.get(domain, domain.rstrip("s"))

    def ncbi_api_key(self):
        return os.environ.get(self.env.get("ncbi_api_key", "NCBI_API_KEY"), "").strip()

    def unpaywall_email(self):
        return (os.environ.get(self.env.get("unpaywall_email", "UNPAYWALL_EMAIL"), "").strip()
                or self.email)

    def default(self, key, fallback=None):
        return self.defaults.get(key, fallback)


def load_config(path=None):
    cfg_path = Path(path or os.environ.get("RESEARCH_PIPELINE_CONFIG") or DEFAULT_CONFIG)
    if not cfg_path.exists():
        raise ConfigError(f"config not found: {cfg_path}")
    with cfg_path.open(encoding="utf-8") as fh:
        raw = json.load(fh)
    return Config(raw, cfg_path)
