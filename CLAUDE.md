# CLAUDE.md — Anaesthetic Research (pipeline v2)

A literature pipeline for a **consultant anaesthetist** building **ANZCA fellowship**
teaching material on the perioperative management of medical **conditions**, surgical
**procedures** and anaesthetic **complications**. Australian English, consultant-to-fellow.

Three Claude Code agents supply the judgement; a stdlib-only Python package supplies
every mechanical step. Nothing here is a server or an app: verify changes by running the
commands and the tests.

## Architecture in one paragraph

Topics come from the workbook **`../Directory.xlsx`** (sheets *Medical Conditions*,
*Procedures*, *Complications*); the workbook **is** the queue — a topic is pending until
`state/progress.json` says otherwise, and `queue review` reports rows added, removed,
renamed or re-categorised before every search. `search` runs every strand for one topic
(Tier A anaesthesia journals, Tier B general medical journals, the agent's nominated
journals, the any-journal guideline strand with Paths A/B/C, seed guidelines, and Tier C
= ANZCA and Association of Anaesthetists documents already in Resources), drops retracted articles, enriches records with
open-access status, citations and publisher, and writes `runs/<domain>/<Category>/<Item>/candidates.json`.
The agent reads every abstract and writes `ranking.json` (classes overview / guideline /
focused / anzca, guideline regions, optional pin/exclude with reasons). `review render`
scores every ranked article (`pipeline/preselect.py`) and pre-ticks the download picks
(up to three overviews and one guideline), then writes `reviews/<domain>/<Category>/<Item>.md` — a tick list, a "Why these
picks" score breakdown, plus a log table of every article (PMID, link, title, tier …).
The user ticks boxes; `collect` reads them into the global
ledger `state/selections.jsonl` (PubMed articles) and `state/anzca_links.jsonl` (Tier C
documents); `download anzca` copies each ticked Tier C document's PDF from its collection
in Resources into `../Resources/Medical Research/<Domain folder>/<Category>/<Item>/`
(filename kept; fetched from the issuer's website when the local copy is absent);
`download bulk` fetches open-access PDFs into the same folder with a `manifest.csv`;
`download libkey` fetches the paywalled remainder through LibKey and the ANZCA library
proxy in the user's own browser session; `download list`/`download sweep` mop up whatever
that could not reach. `download auto` runs collect → anzca → bulk → libkey → reconcile in
one go. The agent then writes `SUMMARY.md` into that folder.

Data flows one way: workbook → runs → reviews → ledger → Resources. Resources is the
downstream source of truth and runs its own intake; never commit into it from here.

## How one topic is searched (plain language)

| Strand | Where it looks | Why |
|---|---|---|
| **Tier A** | the 14 anaesthesia journals, MeSH-anchored, perioperative words required | the core literature |
| **Tier B** | the approved general-medical / surgical / critical-care journals, same query | high-impact trials and reviews outside anaesthesia |
| nominated | up to 3 journals the agent names for this topic | subspecialty evidence (tier "other") |
| guideline | any journal; guideline publication type or title + perioperative anchor (+ crisis phrases for complications) | society guidelines live outside the core journals |
| seed | `config/seeds.csv` must-find PMIDs | recall safety-net |
| **Tier C** | the college and society documents already in Resources — ANZCA professional documents and endorsed guidelines, Association of Anaesthetists guidelines and the Quick Reference Handbook — scored by phrase hits per page | offline; a tick copies the PDF into the topic folder |

Hits are merged by PMID and labelled with their **tier by journal membership**; retracted
articles are dropped; each record is enriched with open-access status, citation count and
publisher. The agent then classifies what it read; the tier is never the agent's call.

## How the download picks are chosen

`review render` scores each ranked PubMed article (weights in `config/pipeline.json` →
`preselect`): tier A 30 / B 15 / other 5 (guidelines 15 / 12 / 10), +10 for *Anaesthesia
and Intensive Care*, recency 20 → 0 by age band (measured from the run date), citations
0 → 15 by band, overview +10, near-overview −8, guideline `scope: topic` +20 (a guideline
about the topic itself beats a general one), guideline region ANZ/UK +10, US or
international +6, EU +3, and +8 / +4 for the first / second entry in its class. Slots: the
three best overviews and the one best guideline — **no filler**, so fewer eligible
articles means fewer picks. The agent may `pin` or `exclude` an article only with a
reason, which the review prints. Every pick's breakdown appears under "Why these picks".
The **focused adjuncts** section is capped at `focused_per_group` (3) per theme by the
same score (`preselect.triage_focused`); pinned entries always stay, and the overflow is
listed under "Other retrieved articles" so it remains tickable. Applies at render time
only — existing reviews are not rewritten. **Re-rendering an existing review never undoes
the user**: every tick box the old file had keeps its state (a pre-ticked pick the user
unticked stays unticked), only ids new to the review get the render default, and the
front matter keeps `status`, `created`, `collected` and `reviewed` (`review.carry_over`).

**Adding Tier C documents to a finished run.** When new college or society documents
arrive in Resources (`aoa refresh --fetch`, a new ANZCA document), `review refresh-tierc
--run <candidates.json>` re-ranks Tier C three times deeper than a search does and merges
the result into that run: existing Tier C records are kept and back-filled (catalogue id,
issuer, url, cleaned title), new ones are appended, PubMed records are untouched, and the
run gains `tierc_refreshed_at`. `--extra "BCIS|cement"` adds phrases the run's own terms
miss. The agent then judges the new rows (`ranking.json`, class `anzca`, with a note) and
re-renders. `search_log.csv` is per run and is not appended to by a refresh.

## Vocabulary

- **Source tier** (deterministic, from `config/journals.json`): `A` the 14 curated
  anaesthesia journals · `B` the approved general-medical / surgical / critical-care titles ·
  `C` college and society documents in Resources (`config/pipeline.json` → `tierc.collections`:
  ANZCA; Association of Anaesthetists) · `other` guideline strand, seeds, nominated journals.
- **Issuer** (Tier C only): who published the document — `ANZCA` or `Association of
  Anaesthetists` — carried as `issuer`/`cite_as` on the record and shown on every review line.
- **Ranking class** (the agent's judgement): `overview` · `guideline` · `focused` · `anzca`.
- **Topic key**: `domain|norm(category)|norm(item)` — the id in `progress.json`.

## Layout

```
config/pipeline.json        roots (Resources, workbook), sheet names, defaults, e-mail, LibKey id
config/journals.json        Tier A and Tier B journal lists + filename abbreviations (edit here, not code)
config/seeds.csv            must-find guideline PMIDs per topic (recall safety-net; migrated from the v1 index)
config/anzca_sources.json   ANZCA website index pages for `anzca refresh`
config/aoa_sources.json     Association of Anaesthetists site (nav + resource API) for `aoa refresh`
pipeline/                   the package — `python3 -m pipeline <group> <command>`
  cli.py                    argument parser and dispatch
  workbook.py  queue.py     stdlib .xlsx reader; queue + Directory.xlsx review
  state.py  ledger.py       atomic JSON/JSONL/CSV; the selections ledger
  pubmed.py  tiers.py       E-utilities (MeSH, Paths A/B/C — v1 queries kept byte-identical); tier index
  enrich.py  seeds.py       OpenAlex / Unpaywall / Crossref enrichment; seed matching
  search.py                 strand orchestration → candidates.json (schema 2)
  tierc.py                  Tier C ranking over every collection in `tierc.collections` (offline)
  anzca_refresh.py  aoa_refresh.py  ANZCA website diff; Association of Anaesthetists index + fetch into Resources
  preselect.py              weighted, explainable choice of the download picks (3 overviews + 1 guideline)
  review.py  selections.py  review.md render/parse; collect
  download/oa.py filer.py bulk.py   OA waterfall; DOI-matching filer; ledger-driven bulk/libkey/auto commands
  download/anzca.py         ticked Tier C documents → PDF copies in the topic folder (local college library, else the ANZCA website)
  download/libkey.py        paywalled remainder via LibKey + ANZCA EZproxy in the user's browser session (Playwright, optional)
  taxonomy.py  naming.py   CSV export; names and filenames
  library.py                state/library_snapshot.json — PDFs actually on disk in Resources (for the dashboard)
runs/  reviews/  state/     tracked pipeline data (see below)
dashboard/                  the GitHub Pages dashboard (static shell; reads this repo live via the API — see below)
.github/workflows/dashboard.yml   deploys dashboard/ to Pages on push
tests/                      `python3 -m unittest discover -s tests -t .` (stdlib, no network)
index/cross_pipeline_index.md   hand-maintained cross-links between the three libraries
.claude/skills/literature-pipeline/SKILL.md   the shared agent protocol (read it first)
.claude/agents/{conditions,procedures,complications}-literature-agent.md   thin per-domain agents
```

**What is tracked here:** everything above plus `runs/` (candidates + rankings —
reproducible, diffable), `reviews/`, `state/`, `STATUS.md`. **Never PDFs** (`*.pdf` is
git-ignored) and never anything under `../Resources`.

## Commands (cwd = this repo)

```bash
python3 -m pipeline queue review [--md] [--apply-renames]   # Directory.xlsx review — run before each search
python3 -m pipeline queue next [--domain d] [--json]         # next pending topic
python3 -m pipeline queue find "<name>"                      # look a topic up (item or alias)
python3 -m pipeline queue status [--md] [--orphans]          # counts; --md writes STATUS.md
python3 -m pipeline search "<term>" --domain d --category "C" --item "I" [--aliases "a|b"] \
    [--add-journals "J1,J2,J3"] [--years N] [--max N] [--no-mesh] [--no-periop-filter] \
    [--crisis-anchors "p1,p2"] [--seeds auto|none|pmids] [--widen-years 25 --append] [--no-tierc] [--no-enrich]
python3 -m pipeline review render --run <candidates.json> --ranking <ranking.json>   # re-render keeps existing ticks + status/collected/reviewed
python3 -m pipeline review refresh-tierc --run <candidates.json> [--extra "p1|p2"] [--dry-run]   # merge newly arrived Tier C documents into an existing run
python3 -m pipeline review check <review.md>
python3 -m pipeline state mark "<key>" --status <status> [--run id] [--set k=v]
python3 -m pipeline collect [--pull] [--dry-run]
python3 -m pipeline download auto [--pull] [--login] [--limit N] [--retry] [--no-library] [--dry-run]   # collect → anzca → bulk → libkey → reconcile
python3 -m pipeline download anzca [--retry] [--no-web] [--dry-run]   # ticked ANZCA documents → PDF copies in their topic folders
python3 -m pipeline download bulk [--only-oa] [--publisher X] [--limit N] [--dry-run]
python3 -m pipeline download libkey [--login] [--publisher X] [--pmid a,b] [--limit N] [--retry] [--include-pending] [--dry-run]
python3 -m pipeline download list [--publisher X] [--unavailable] | seed | sweep [--dry-run] | status [--fix]
python3 -m pipeline download unavailable --pmid a,b [--reason "…"] [--undo] [--dry-run]   # confirmed not obtainable → topic can complete
python3 -m pipeline anzca refresh [--dry-run] [--fetch-new-to-inbox]
python3 -m pipeline anzca rank "<term>" [--aliases "a|b"]     # Tier C ranking, every collection (debug)
python3 -m pipeline aoa refresh [--dry-run] [--fetch]         # Association of Anaesthetists guidelines + QRH → Resources/Association of Anaesthetists/
python3 -m pipeline taxonomy export-csv          # regenerate ../anzca-taxonomy-concise.csv from the workbook
python3 -m pipeline library snapshot [--dry-run]  # state/library_snapshot.json — PDFs on disk in Resources (also refreshed by download bulk/sweep/status and collect)
```

`NCBI_API_KEY` (optional, higher PubMed rate limit) and `UNPAYWALL_EMAIL` (defaults to
`config/pipeline.json` → `email`) are read from the environment.

## Library access — the paywalled remainder (`download libkey`)

Anything the OA waterfall cannot reach is fetched with the user's **own ANZCA library
entitlement**: LibKey (`https://libkey.io/libraries/1231/<doi>`) resolves the DOI and hands
off to the college's EZproxy (`login.ezproxy.anzca.edu.au`), which fronts Wiley, ClinicalKey
(Elsevier), OUP, SAGE, LWW and the rest. `pipeline/download/libkey.py` drives that chain in a
persistent Chromium profile (Playwright) kept in `~/Library/Application Support/AnaestheticResearch/browser`
— outside the repo and outside iCloud. Settings: `config/pipeline.json` → `library_access`.

- **One-time setup:** `pip3 install --user playwright && python3 -m playwright install chromium`,
  then either `download libkey --login` (a window opens; log in once; the session cookies are
  saved for later headless runs) **or** create a Keychain item so runs never need a window:
  `security add-generic-password -s anzca-library -a <college id> -w`. The pipeline reads that
  item only to fill the EZproxy form; it never stores, logs or prints the password.
- Per article it tries, in order: a flagged-OA link in the browser, LibKey's *Download PDF*
  and *Article link* (or, when LibKey has no route, the DOI itself through the proxy), then on
  the landing page its own PDF links (`citation_pdf_url`, anchors naming this article's DOI or
  PII — reference-list PDFs are dropped), PDFs held by an embedded viewer (Ovid), and publisher
  URL templates (Wiley `pdfdirect`, SAGE, Springer, ClinicalKey watermarked PDF by PII). For
  Elsevier DOIs that land on ScienceDirect it re-tries the same PII on ClinicalKey, because
  ScienceDirect refuses automated PDF delivery. Every capture is byte-verified as `%PDF` and
  DOI-checked (a PDF whose embedded DOIs are all someone else's is rejected) before it is
  filed under the ledger filename.
- Known limits: titles only on ScienceDirect (e.g. older *Best Practice & Research*) stay
  `manual` with a note — use `download list` + your browser + `download sweep`.
- Etiquette is built in: one article at a time, `delay_seconds` (10 s) between articles,
  `batch_limit` (25) per run, an anti-bot page is never challenged (the row stays `manual`
  with a note), and a failed row waits `retry_after_days` (7) unless `--retry`.
- Exit codes: 3 = a login is needed (nothing lost; run `--login`), 2 = Playwright missing.
  Each attempt is stamped on the ledger row (`libkey{tried_at, attempts, note}`; the note is
  also `reason`), so `download list` shows why an article is still manual.

## Data formats (the contracts)

- **`candidates.json` (schema 2)** — `topic{}`, `mesh[]`, `settings{}`, `queries[]` (exact
  PubMed term, timestamp, hits per strand), `results[]`, `excluded[]` (retracted).
  PubMed record: `pmid, title, journal, year, first_author, doi, pmcid, publication_types,
  abstract, abstract_snippet, pubmed_url, doi_url, tier, strands[], oa{is_oa, oa_status,
  pdf_url, license}, publisher{name, doi_prefix}, cited_by_count`. Tier C record:
  `source:"anzca", tier:"C", catalogue_id, doc_code, title, year, path, extracted, url,
  collection_key (anzca|aoa), issuer, cite_as, score, matched_terms, hits[{page, snippet}]`
  — `source:"anzca"` is the schema-2 tag for every Tier C record whatever the issuer.
- **`ranking.json`** — `run_id, tier_a_note, journals_nominated[], notes{}, entries[{pmid|cid,
  class, group, note, region, issuing_body, near, twin_pmid, pin, exclude}]`. `review render`
  rejects unknown or retracted ids, bad regions, malformed pins/excludes and ranked twins;
  legacy `preselect` flags are ignored with a warning.
- **`review.md`** — YAML-ish front matter (`run_id, domain, category, item, candidates,
  folder, preselected, status, created, collected, reviewed`), tick sections, a collapsed "tick
  anyway" list of unranked articles, the search-log table, collapsed queries and
  abstracts, agent notes. Selectable lines end in `<!-- sel pmid=N -->` or `<!-- sel cid=… -->`.
  `reviewed: <ts>` is set by the dashboard's "Done reviewing" (or by hand); `collect`
  then marks the topic `reviewed` when nothing is ticked, `collected` when something is.
- **`state/library_snapshot.json`** — `{schema, taken_at, folders{<Resources folder>:
  {domain, category, item, pdfs[{name, bytes, mtime}], has_manifest, has_summary,
  manifest[{pmid, filename, status}]}}, totals}`. Resources git-ignores PDFs and
  manifests, so this is the only tracked record of what is physically in the library.
- **`state/workbook_snapshot.json`** — the tracked copy of the workbook (`queue review`
  writes it): every topic with `domain, category, item, aliases, row, category_syllabus,
  lo_codes, notes`. The dashboard reads topics from here, never from the .xlsx.
- **`state/selections.jsonl`** — one row per `pmid × target folder`: ids, links (PubMed +
  DOI, both LibKey-Nomad-friendly), `target{domain, folder, filename}` (filename fixed at
  selection time), `oa{}`, `selected_by (agent|user|legacy)`, `status (pending|downloaded|
  manual|filed|skipped|unavailable)`, `source`, timestamps, and for `unavailable` rows the
  `reason` and `unavailable_at` (`download unavailable`: the user confirmed the article cannot
  be obtained; it leaves `download list`/`libkey`, stays in the manifest with its status, and a
  PDF that turns up later is still filed by `sweep`). `selections.csv` is a generated export.
- **`state/anzca_links.jsonl`** — one row per `catalogue id × target folder` for ticked
  Tier C documents: `cid, doc_code, title, year, issuer, path` (the PDF under
  `ANZCA Standards of Practice/` or `Association of Anaesthetists/`), `extracted, url`
  (public web URL from the last `anzca refresh` / `aoa refresh`, if any), `folder, domain,
  run_id, linked_at, status (pending|filed|manual|skipped), filename, source
  (library-copy|anzca-web), filed_at, reason, attempts`. `download anzca` keeps the
  **filename the document has in Resources** (CONVENTIONS §1) and never writes into the
  source collection itself — a missing local copy is fetched from the issuer's website
  straight into the topic folder, or left `manual` with the reason.
- **`state/aoa_index.json` / `state/aoa_changes.md`** — the Association of Anaesthetists
  website as last seen by `aoa refresh`: per guideline page `title, year, category, state,
  doi, download_url, extra_links[], local_file` (the Resources path it files to), plus the
  QRH; the report lists new / changed / vanished documents, what is not yet in Resources,
  and journal-hosted guidelines that have no download link (consult by DOI).
- **`state/progress.json`** — per topic key: `status, run_id, review, searched_at,
  collected_at, attempts, last_error, counts`. A `collected` topic becomes `downloaded`
  when every ledger row *and* every Tier C copy for its folder is filed, skipped or
  unavailable; `download unavailable --undo` returns such a topic to `collected`.
- **`state/search_log.csv`** — every article of every search (run_id, topic, PMID, link,
  title, tier, strands, journal, year, OA, publisher, class, preselected).
- **`manifest.csv`** in each Resources folder — v1 column layout (`pmid, year,
  first_author, journal, doi, filename, status, source, pubmed_url, best_link,
  free_resource`) so `Resources/scripts/build_catalogue.py` keeps reading doi/pmid/url.
  Tier C copies appear as rows with an empty `pmid`, `journal: ANZCA` and
  `source: anzca-copy`; Resources' intake (`scripts/lib.py`) skips those files so the
  college document is catalogued and text-extracted once, at its original path.

## Rules

- Australian English; ANZCA framing; prefer ANZ/UK sources, then US, then EU, then Canada.
- Provenance: every citation traces to `candidates.json`; Tier C documents are cited by
  issuer — ANZCA by code and year (`[ANZCA PG07, 2024]`), the Association of Anaesthetists
  by title and year (`[AoA Malignant hyperthermia, 2021]`, `[AoA QRH 3-8, 2023]` for a
  handbook card); the copy in the topic folder is a convenience — the catalogue entry is
  the original under its collection folder. Other society guidance outside PubMed is
  named to consult, never cited.
- `aoa refresh --fetch` writes only into `Resources/Association of Anaesthetists/` and
  never overwrites a file; a newer edition online is reported in `state/aoa_changes.md`
  for the user to replace by hand (keep the old file, mark it `superseded` in the catalogue).
- Retracted articles never appear anywhere downstream of `search`.
- Filenames `YEAR_FirstAuthor_JournalAbbrev_Short-Title.pdf` come from `naming.build_filename`
  via the ledger; nothing else names a PDF.
- Only byte-verified `%PDF` files are ever saved; no HTML-to-PDF, no anti-bot circumvention.
  Paywalled access is the user's own library session (see above); the pipeline never asks
  for, stores or logs credentials.
- Categories and items come from the workbook. Never invent a folder. To re-categorise,
  edit the workbook, run `taxonomy export-csv`, then the workspace's
  `python3 ../scripts/sync_taxonomy.py --plan-moves` / `--apply-moves`.
- `.claude/settings.json` allows `python3 -m pipeline …`, `python3 -m unittest …` and the
  git verbs the loop needs; a new command needs no new entry.

## Dashboard (`dashboard/` → GitHub Pages)

https://mitch-deck.github.io/AnaesthetiC-Research-Assistant/ — a phone/desktop view of
the queue, the reviews awaiting the user, ticked articles still to download, and the
library. The published page is an **empty static shell** (vanilla HTML/JS, no build);
it reads `state/*.json(l)`, `reviews/**` and `runs/**` from this private repo and
`SUMMARY.md` / `catalogue/catalogue.json` from Resources **at runtime through the
GitHub API** with a fine-grained token the user pastes once per device, so nothing
clinical is ever published. It **writes only `reviews/*.md`**: a tick flips one `[ ]`
↔ `[x]`, "Done reviewing" sets `reviewed:` in the front matter, each as a commit
(`dashboard: <Item> — tick 2, untick 1`). Those commits are why `collect --pull` pulls
first. Keep `review.py`'s line format and `SEL_RE` stable, or update
`dashboard/js/review.js` (a mirror of the parser; `dashboard/selftest.html` tests it)
in the same change. `.github/workflows/dashboard.yml` deploys on any push touching
`dashboard/`. Details: `dashboard/README.md`.

## Machine notes

macOS, Python 3.9 (stdlib only — no `match`, no `X | Y`); PyYAML and poppler
(`pdftotext`) are installed for the Resources intake scripts. Playwright (user
site-packages + its Chromium build in `~/Library/Caches/ms-playwright`) is the one optional
dependency, imported lazily by `download libkey` only; every other command must keep working
without it. Resources lives in iCloud
(`../Resources`); PDFs there are git-ignored and iCloud is their only backup. PDFs the v1
pipeline had already retrieved were folded into their v2 topic folders and recorded in
the ledger as `filed`, so `download bulk` copies an article already in the library rather
than fetching it again.
