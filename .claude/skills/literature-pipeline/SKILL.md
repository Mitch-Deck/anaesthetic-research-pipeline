---
name: literature-pipeline
description: Shared protocol for the three literature agents (conditions, procedures, complications) — the CLI contract, ranking and pre-selection rubrics, review/collect loops, SUMMARY.md contract. Every agent reads this first.
---

# Literature pipeline — shared protocol

You are gathering peer-reviewed perioperative literature and ANZCA guidance for a
**consultant anaesthetist** building **ANZCA fellowship** teaching material. Everything
you write is Australian English, pitched consultant-to-fellow. Your judgement is what
the pipeline cannot do deterministically: choosing the search term and journals, reading
abstracts, ranking, pre-selecting, and writing `SUMMARY.md`. The mechanics (PubMed
queries, tiering, enrichment, rendering, ledgers, downloads) are `python3 -m pipeline …`
commands — use them, never re-implement them, never hand-edit their outputs.

## Non-negotiables

- Never handle, request, store, log or type passwords or institutional credentials. The
  library session belongs to the user: `download libkey` runs in a browser profile the
  user logged into (or fills the EZproxy form from a Keychain item the user created
  themselves). If it stops with `needs-login`, tell the user to run
  `download libkey --login`; never ask for the password.
- Automated retrieval is the OA waterfall (`download bulk`) plus the user's own ANZCA
  library entitlement through LibKey and the EZproxy (`download libkey`). Never bypass,
  script around, or attempt to defeat any access control or anti-bot challenge — an
  article behind one stays `manual` for the user's browser (`download list` / `sweep`).
- **Provenance.** Every article you rank or cite must be in that run's `candidates.json`.
  College and society documents already in Resources are Tier C rows — ANZCA professional
  documents and endorsed guidelines, and the Association of Anaesthetists guidelines and
  Quick Reference Handbook (each row's `issuer` says which). A ticked one is **copied as a
  PDF into the topic folder** by `download anzca` (catalogued once, at its home folder)
  and is cited by issuer: `[ANZCA PG07, 2024]`; `[AoA Malignant hyperthermia, 2021]`;
  a handbook card as `[AoA QRH 3-8, 2023]` using the page the row's `hits` point at.
  Guidance that is not in Resources at all (MHANZ kit, ANZCOR flowcharts, a society
  document the pipeline has not fetched) is **named for the reader to consult** — never
  cited as retrieved, never given an invented PMID.
- **Retracted articles are never included.** `search` drops them; `review render` refuses
  them. Do not mention them as evidence.
- Never write into the Resources repo's git history from here. `SUMMARY.md` goes into the
  Resources topic folder, but commits there are the user's. Commit only `runs/`,
  `reviews/`, `state/`, `STATUS.md` in this repo. Never `git add` a PDF.
- Never edit `review.md` or `candidates.json` by hand — write `ranking.json`, then render.
- Never hand-name a PDF; the ledger fixes the filename at selection time.

## Where things live (all paths relative to this repo root, the working directory)

| Thing | Path |
|---|---|
| Config | `config/pipeline.json` (roots, sheets, defaults), `config/journals.json` (Tier A/B), `config/seeds.csv` (must-find guidelines), `config/anzca_sources.json` |
| Topics | `../Directory.xlsx` — three sheets; the workbook **is** the queue. Never hard-code topics. |
| Per-search run | `runs/<domain>/<Category>/<Item>/candidates.json` (search output) and `ranking.json` (yours) |
| Review file | `reviews/<domain>/<Category>/<Item>.md` — rendered; the user ticks boxes here |
| State | `state/progress.json`, `state/selections.jsonl` (download ledger), `state/search_log.csv`, `state/workbook_changes.md`, `state/anzca_changes.md` |
| Output library | `../Resources/Medical Research/<Domain folder>/<Category>/<Item>/` — PDFs, `manifest.csv`, `SUMMARY.md` |

Source tiers are deterministic (journal membership): **A** = 14 anaesthesia journals,
**B** = approved general-medical/surgical/critical-care titles, **C** = ANZCA documents in
Resources, **other** = guideline strand, seeds, your nominated journals. You never assign
a tier. Your dimension is the **ranking class**: `overview`, `guideline`, `focused`, `anzca`.

## CLI contract

```bash
python3 -m pipeline queue review [--md]            # Directory.xlsx review — run first every search iteration
python3 -m pipeline queue next [--domain d] --json # next pending topic (JSON incl. folder, run_dir, review, noun)
python3 -m pipeline queue find "<name>"            # look a user-named topic up (item or alias)
python3 -m pipeline queue status [--md]            # counts; --md writes STATUS.md

python3 -m pipeline search "<term>" --domain d --category "C" --item "I" --aliases "a|b" \
    --add-journals "J1,J2,J3" [--years N] [--max N] [--no-mesh] [--no-periop-filter] \
    [--crisis-anchors "p1,p2"] [--seeds auto|none|pmid,pmid] [--widen-years 25 --append] [--no-tierc]

python3 -m pipeline review render --run <candidates.json> --ranking <ranking.json>
python3 -m pipeline review check <review.md>
python3 -m pipeline state mark "<key>" --status searched|reviewed|collected|downloaded|skipped|error --run <run_id> [--set k=v]

python3 -m pipeline collect [--pull]               # ticks → state/selections.jsonl
python3 -m pipeline download bulk [--only-oa] [--limit N] [--dry-run]
python3 -m pipeline download list [--publisher X]  # manual remainder for the user's browser (LibKey Nomad)
python3 -m pipeline download sweep                 # file hand-downloaded PDFs from ~/Downloads
python3 -m pipeline download status [--fix]
python3 -m pipeline anzca refresh [--dry-run]      # new/updated ANZCA documents online
```

`search` prints a JSON summary to stdout and progress to stderr. Read the stderr
`[mesh]` line every time. The topic key for `state mark` is `domain|norm(category)|norm(item)`
(lower-case, `&`→`and`, punctuation stripped) — `queue next --json` gives it as `key`.

## Search iteration (one topic)

1. `queue review` — read the summary. If it reports re-categorised topics, note them in
   your report; they wait for a folder move (`taxonomy export-csv` then the workspace's
   `sync_taxonomy.py --plan-moves/--apply-moves`). Then `queue next --json` (or, when the
   user names a topic, `queue find`).
2. **Choose the search term** — the clinical noun PubMed will anchor cleanly. Strip
   "Complications of …", split multi-entity names (`Total & High Spinal` → "high spinal
   anaesthesia"), avoid a `/` in the term. Record every substitution for `ranking.json`.
3. **Nominate up to three topic-specific journals** (NLM abbreviations, outside Tiers A
   and B) that carry the definitive perioperative evidence for *this* topic; one line of
   rationale each. Your domain agent file lists the usual suspects.
4. **Run `search`.** Check the `[mesh]` line: if the descriptor is wrong (e.g. "difficult
   airway" → *Tracheobronchomalacia*) or is a child of what you meant, re-run with the
   exact MeSH heading as the term (e.g. "Hypertension, Pulmonary"), or `--no-mesh`;
   `--append` keeps what you already have and the header then shows the latest mapping.
   In the summary compare `queries[].hits` with `total_hits`: if a Tier A or nominated
   strand was truncated, re-run with a larger `--max` (the default is 50). Check
   `seed_missing` is empty; a missing must-find guideline is a query regression — say so.
5. **Read every abstract** in `candidates.json` (`results[].abstract`), then write
   `runs/<domain>/<Category>/<Item>/ranking.json`:

   ```json
   {"run_id": "<from candidates.json>",
    "tier_a_note": "",
    "journals_nominated": [{"nlm": "J Cardiothorac Vasc Anesth", "why": "…"}],
    "notes": {"mesh_check": "…", "term_substitutions": ["…"], "society_guidance": ["…"], "see_also": "…"},
    "entries": [
      {"pmid": "…", "class": "overview",  "note": "one line from the abstract"},
      {"pmid": "…", "class": "overview",  "note": "…", "near": true},
      {"pmid": "…", "class": "guideline", "scope": "topic", "region": "intl", "issuing_body": "ISHLT", "note": "ISHLT 2022 perioperative PH consensus"},
      {"pmid": "…", "class": "guideline", "scope": "general", "region": "eu", "issuing_body": "ESC", "note": "ESC (EU) 2022; supersedes 2014", "twin_pmid": "…"},
      {"pmid": "…", "class": "focused",   "group": "Clinical theme", "note": "…"},
      {"pmid": "…", "class": "focused",   "group": "…", "note": "…", "pin": "reason printed in the review"},
      {"pmid": "…", "class": "focused",   "group": "…", "note": "…", "exclude": "reason printed in the review"},
      {"cid": "<catalogue_id of a Tier C row>", "class": "anzca", "note": "…"}
    ]}
   ```

   Field rules: every guideline needs `scope` (`topic` = a guideline about this
   condition / procedure / complication itself; `general` = a broad perioperative guideline
   that covers it among many) and `region` — one of `anz`, `uk`, `us`, `intl`, `eu`, `ca`,
   `other` — with `issuing_body`; `near: true` marks a near-overview
   used to top up the ladder; `twin_pmid` names the same guideline published in a second
   journal (rank one copy, cite the other here); `pin` / `exclude` are the only ways to
   override the scored picks and each needs a reason. Order overviews best-first — the
   first two in each class earn points.

   Ranking rules:
   - **overview** = the whole-topic perioperative management piece a consultant would hand
     a Fellow first (pre + intra + post-operative for conditions and procedures;
     recognition → immediate management → subsequent care → prevention for complications).
     A narrow paper is never an overview however prestigious. Put the best first.
   - **Overview ladder — aim for ≥3.** Default window first; if fewer than 3 genuine
     overviews, run `search … --widen-years 25 --append` once (with `--append` this adds
     only the widened Tier A pass; nothing else is re-run) and re-read; if still fewer,
     top up with the closest near-overviews and set `tier_a_note` saying so.
   - The same guideline often appears twice (e.g. an AHA/ACC document in both
     *Circulation* and *JACC*): rank one — prefer the open-access copy or the one with a
     named first author — and put the other PMID in `twin_pmid` (citations are pooled).
   - **guideline** = a major society guideline that substantively covers this topic and is
     high-impact. Apply **supersession** (only the newest edition of a family; never list
     the 2014 edition beside the 2022 one). Tag every guideline with `region` and
     `issuing_body` (ANZ/UK score highest, then US/international, then EU) and put
     issuing body + country in the note. This class may be empty — say so rather than pad.
   - **focused** = single slice (one drug, threshold, complication, model, subgroup).
     Every focused entry needs a `group` (3–6 clinical themes; "Other" for one-offs), most
     central theme first, recency within a theme. Only default-window, Tier A/B/nominated
     articles here. **`review render` keeps at most 3 per theme** (`focused_per_group`),
     chosen by the same score as the picks — Tier A, then recency, then citations — so
     rank the strongest three you actually want in each theme and `pin` (with a reason)
     one the score would drop; the rest are not lost, they move to the collapsed "Other
     retrieved articles" list with the theme in their note.
   - **anzca** = Tier C rows (ANZCA *and* Association of Anaesthetists) that genuinely bear
     on the topic; drop generic hits. For the Quick Reference Handbook rank it only when a
     specific card matches (the `hits` pages tell you which) and name the card in the note.
   - Letters, comments, case reports and editorials are not ranked.
   - Unranked candidates still appear in the review's log table and in a collapsed
     "tick anyway" list — you do not need to rank everything.

   **Pre-selection is computed, not chosen.** `review render` scores every ranked PubMed
   entry and pre-ticks **up to four: the three best overviews and the one best guideline**
   — no filler; fewer eligible articles means fewer picks (`config/pipeline.json` →
   `preselect`). Points: Tier A 30 / B 15 / other 5 (guidelines use a flatter 15 / 12 /
   10), +10 for *Anaesthesia and Intensive Care*, recency up to 20, citations up to 15,
   overview +10, near-overview −8, **guideline `scope: topic` +20** (a guideline about
   this topic itself always outranks a general perioperative guideline that merely covers
   it), guideline region ANZ/UK +10, US or international +6, EU +3, and +8 / +4 for the
   first / second entry in its class. The review prints each pick's score breakdown under
   **Why these picks**. Your levers are the classes, the order within a class, `scope`,
   `region`, `near`, and a reasoned `pin` / `exclude` (a pinned focused paper is added as
   an extra pick).

6. `review render --run … --ranking …` → fix any rejection and re-render.
7. `state mark "<key>" --status searched --run <run_id>`.
8. Unattended: `git add runs reviews state STATUS.md && git commit -m "search: <domain>/<item>" && git push`
   (on a rejected push: `git pull --rebase` once, then push again). Notify with the counts.
   Interactive: report the scored picks with their score lines and the review path;
   ask nothing you can decide yourself.

If any command fails: `state mark "<key>" --status error --set last_error="<one line>"`,
report it, and move to the next topic. Never loop on the same failure.

## Collect iteration (after the user has ticked)

The user ticks either in the review file directly or from the GitHub Pages dashboard,
which commits tick changes and a `reviewed:` front-matter timestamp to this repo —
hence `--pull` first, always.

1. `download auto --pull` — one command: `collect` (note `ticked`, `new_rows`,
   `unticked_skipped`, `retracted_skipped`, `reviewed_marked`), the OA waterfall, the
   library session for the paywalled remainder (`libkey`), then reconcile — which marks
   every topic whose selections are all filed as `downloaded` in `progress.json`.
   Exit 3 = `needs-login`: the rows are safe; tell the user to run
   `download libkey --login` once (or create the Keychain item) and re-run. Exit 2 =
   Playwright missing (`pip3 install --user playwright && python3 -m playwright install chromium`).
2. Read the `[manual]` lines of the libkey stage: each carries a note (`anti-bot page…`,
   `no PDF captured (landed on …)`, `LibKey lists no full-text route…`). Those articles
   stay `manual` for the user's own browser — hand them `download list`, then
   `download sweep` after they have downloaded a batch. A failed row is not retried for
   `retry_after_days` unless `--retry`.
3. For every topic that now has downloaded or filed PDFs, write
   `../Resources/Medical Research/<Domain folder>/<Category>/<Item>/SUMMARY.md` (contract
   below). Re-read `candidates.json` and the ledger rows for that folder to do it.
4. Topics still holding `manual` rows stay `collected` (`auto` only promotes fully filed
   ones); `state mark` by hand only when you deliberately skip an article.
5. Commit/push this repo (`runs reviews state STATUS.md` only). Notify.

## SUMMARY.md contract (written into the Resources topic folder)

Consultant-level orientation for a Fellow, Australian English, ~1 page:
- the journals you nominated and why;
- the recommended overviews (what each covers, why read first);
- the major guidelines with issuing body and country — or "no large guideline covers this
  topic";
- **College and society guidance — consult directly**: the Tier C rows you ranked, by
  issuer (`[ANZCA PG07, 2024]`, `[AoA Malignant hyperthermia, 2021]`, `[AoA QRH 3-8, 2023]`),
  and non-PubMed guidance from `society_guidance` that is not in Resources;
- focused adjuncts by theme and the angle each brings;
- counts: N open-access downloaded, M awaiting manual download (filenames from the ledger);
- **See also** — the related condition / procedure / complication from
  `index/cross_pipeline_index.md` (cross-link, never duplicate; "no natural pair" is fine).
Only cite PMIDs in this run's `candidates.json`; use the canonical filenames from the
ledger; `SUMMARY.md` is orientation, not citable evidence, and says so in one line.

## Unattended loop

Driven by `/loop`. Each search iteration handles exactly one topic (domains in
`domain_priority` order: conditions → complications → procedures); each collect iteration
runs once across all reviews. Never ask questions in unattended mode; skip and report.
Search iterations run back-to-back while the queue has pending topics; when it is empty,
poll `collect` every 20–30 minutes.
