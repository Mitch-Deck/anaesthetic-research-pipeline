# Running the research pipeline — a user's crib sheet

What to type, in the order you normally need it. Two kinds of thing appear below:

- **Prompts to Claude** (in quotes) — for the steps that need judgement: choosing search
  terms, reading abstracts, ranking, writing summaries. Type them in Claude Code with this
  folder open.
- **Commands** (in code blocks) — for the mechanical steps you run yourself in a terminal.

Every command assumes your terminal is in this folder:

```bash
cd "~/Library/Mobile Documents/com~apple~CloudDocs/Projects/Anaesthetic Research"
```

The workbook `../Directory.xlsx` is the queue: a topic is pending until it has been
searched. You never need to tell the pipeline which topic is next.

## The cycle at a glance

```
edit Directory.xlsx  →  "search <topic>" (Claude)  →  tick in the dashboard
        →  python3 -m pipeline download auto --pull  →  "write the summary" (Claude)
```

## Step 1 — Searching (ask Claude)

Three agents do the searching, one per sheet of the workbook: `conditions-literature-agent`,
`procedures-literature-agent`, `complications-literature-agent`. Any of these prompts
starts one:

- "search Aortic Stenosis"
- "search the next 5 pending procedures"
- "overnight batch: search (complications)"
- "search Laryngospasm, widen the Tier A window to 25 years"

The agent runs `queue review` first (it reports anything you changed in the workbook), then
searches, reads every abstract, ranks, and renders a review file at
`reviews/<domain>/<Category>/<Item>.md` with the download picks already ticked.

Handy commands if you want to look before asking:

```bash
python3 -m pipeline queue next --domain conditions   # what would be searched next
python3 -m pipeline queue find "CABG"                # is a topic in the workbook, under which name
python3 -m pipeline queue status --md                # counts per domain; rewrites STATUS.md
python3 -m pipeline queue review --md                # what changed in Directory.xlsx since last time
```

## Step 2 — Ticking

Open the dashboard, https://mitch-deck.github.io/AnaesthetiC-Research-Assistant/ (paste your
GitHub token once per device). Each review shows the pre-ticked picks, the reasoning, and every
other article found. Tick or untick, then press **Done reviewing**. Each change is a commit to
this repo, which is why the download step below pulls first.

Without the dashboard, edit the review file directly: change `[ ]` to `[x]` on the lines you
want, and set `reviewed:` in the front matter to any timestamp.

## Step 3 — Downloading

One command does everything after ticking:

```bash
python3 -m pipeline download auto --pull
```

It runs five stages and prints a JSON summary after each:

1. **collect** — pulls the dashboard's commits, reads every tick into the ledger
   `state/selections.jsonl` (articles) and `state/anzca_links.jsonl` (ANZCA documents),
   marks the topics `collected`.
2. **anzca** — copies each ticked college or society document (ANZCA, or the Association
   of Anaesthetists guidelines and Quick Reference Handbook) from its folder in Resources
   into the topic folder, keeping its filename. If the PDF is not on this machine (iCloud
   not downloaded, or never held) it is fetched from the issuer's website instead;
   otherwise the row is left `manual` with a reason.
3. **bulk** — fetches open-access PDFs (Unpaywall, Europe PMC, PMC, OpenAlex, Crossref).
4. **libkey** — fetches the paywalled remainder through LibKey and the ANZCA library proxy,
   in a browser session of your own (see below). Up to 25 articles per run, ten seconds apart.
5. **reconcile** — marks every topic whose selections (articles and ANZCA copies) are all
   filed as `downloaded`, and checks the ledger against the PDFs on disk.

PDFs land in `../Resources/Medical Research/<Domain>/<Category>/<Item>/` — articles named
`YEAR_Author_Journal_Short-title.pdf`, college and society documents under the filename
they have in Resources — with a `manifest.csv` beside them. Those copies are for reading in
context: the catalogue still lists each document once, at its home under
`ANZCA Standards of Practice/` or `Association of Anaesthetists/`, and the Resources
intake deliberately skips the copies.

## Keeping the college and society documents current

Tier C ranks whatever is in those two Resources folders, so refresh them now and then:

```bash
python3 -m pipeline anzca refresh                 # what changed on the ANZCA website (report only)
python3 -m pipeline aoa refresh --fetch           # Association of Anaesthetists: index the site and
                                                  # download any guideline or QRH not yet in Resources
cd ../Resources && python3 scripts/build_catalogue.py && python3 scripts/extract_text.py && python3 scripts/render_catalogue.py
```

Topics searched before a new document arrived do not see it automatically. Ask Claude to
"refresh Tier C for <topic>": it runs `review refresh-tierc` on that run, judges the new
rows and re-renders the review — your existing ticks and the review's status are kept.

`aoa refresh` files each guideline as `Title - Year - Association of Anaesthetists.pdf`
under `Resources/Association of Anaesthetists/Guidelines/` (the Quick Reference Handbook
under `…/Quick Reference Handbook/`). It never overwrites: a newer edition online is
listed in `state/aoa_changes.md` for you to swap by hand. A guideline the society only
publishes in the journal (no PDF on its site) is listed there with its DOI. The Resources
intake afterwards is what makes the new documents searchable.

Useful variations:

```bash
python3 -m pipeline download auto --pull --limit 60   # bigger library batch this run
python3 -m pipeline download auto --pull --retry      # re-try articles that failed in the last 7 days
python3 -m pipeline download auto --dry-run           # show what would happen, change nothing
python3 -m pipeline download libkey --pmid 12345678   # one article only
```

Exit codes that ask something of you:

- **3** — the library session is missing or has expired. Run the login command below, then
  re-run `download auto`.
- **2** — Playwright (the browser driver) is not installed:
  `pip3 install --user playwright && python3 -m playwright install chromium`

## The library session

Paywalled articles are fetched with your own ANZCA library access. The pipeline never sees
or stores your password. Two ways to give it a session:

**Log in once in a window** (the session then lasts for later headless runs, typically
until the college's proxy expires it):

```bash
python3 -m pipeline download libkey --login
```

A browser window opens on the ANZCA EZproxy page. Enter your College ID and password, and
leave the window alone. The run detects the login, saves the session cookies, and starts
fetching.

**Or let it log in by itself.** Put the password in your own Keychain and the pipeline
reads it only to fill the proxy's login form:

```bash
security add-generic-password -s anzca-library -a <your college ID> -w
```

macOS asks once whether python3 may read that item; choose *Always Allow*.

The browser profile and saved cookies live in
`~/Library/Application Support/AnaestheticResearch/browser`, outside iCloud and outside git.
Delete that folder to forget the session.

## The leftovers

A few articles always stay `manual`. The reasons the run prints:

- *ScienceDirect refuses automated PDF delivery* — older BJA and Best Practice & Research
  titles that exist only on ScienceDirect, which blocks automated browsers.
- *landed on login.ezproxy… LibKey had no route* — the college library does not subscribe
  to that journal (JAMA and Circulation, for example).
- *no DOI* — nothing to resolve.

Fetch those yourself:

```bash
python3 -m pipeline download seed      # remember what is already in ~/Downloads
python3 -m pipeline download list      # links, publisher, and the filename each will get
#   …download them in your browser (LibKey Nomad works on both links)…
python3 -m pipeline download sweep     # files each new PDF by the DOI inside it
python3 -m pipeline download status    # ledger vs disk; add --fix to repair statuses
```

### Articles you cannot get at all

When an article is genuinely out of reach (the college library has no subscription and
there is no open-access copy), mark it so instead of leaving it on the manual list for ever:

```bash
python3 -m pipeline download unavailable --pmid 32692391,34905026 --reason "JAMA: no library subscription"
python3 -m pipeline download list --unavailable          # what has been marked, and why
python3 -m pipeline download unavailable --undo --pmid 32692391   # changed your mind / new subscription
```

An `unavailable` article drops off `download list` and the dashboard's manual list, stays in
the ledger and the folder's `manifest.csv` with its reason, and **no longer holds the topic
open** — once everything else is filed the topic becomes `downloaded`. The dashboard shows
the topic as downloaded with an *n unavailable* chip and lists the articles under *Not
obtainable*. If a PDF turns up later, drop it in `~/Downloads` and `download sweep` still
files it; `--undo` puts the article back on the manual list and the topic back to
`collected`.

## Step 4 — Summaries (ask Claude)

Once a topic's PDFs are in, ask for its orientation page:

- "write the SUMMARY.md for Laryngospasm"
- "collect selections and write summaries for everything downloaded today"

The agent writes `SUMMARY.md` into the topic's folder in Resources (one page: recommended
overviews, major guidelines with issuing body, ANZCA documents to consult, gaps). It is
orientation only and never a citable source.

Then run the Resources intake so the new PDFs are catalogued and text-extracted:

```bash
cd ../Resources && python3 scripts/build_catalogue.py && python3 scripts/extract_text.py && python3 scripts/render_catalogue.py
```

Commit inside `Resources/` from `Resources/`, never from here.

## Housekeeping

- **Changed the workbook?** Run `python3 -m pipeline queue review --md` to see what moved.
  For a re-categorised topic: `python3 -m pipeline taxonomy export-csv`, then from the
  workspace folder `python3 scripts/sync_taxonomy.py --plan-moves` and `--apply-moves`.
- **Commit this repo after a run** (only these paths; PDFs are git-ignored everywhere):

  ```bash
  git add runs reviews state STATUS.md && git commit -m "state: <what happened>" && git push
  ```

- **Tests** (no network, a few seconds): `python3 -m unittest discover -s tests -t .`

## Quick reference

| Command | Does | When |
|---|---|---|
| `download auto --pull` | collect → ANZCA copies → open access → library → reconcile | after ticking |
| `download anzca [--retry]` | ANZCA document copies alone (`--retry` for rows left manual) | rarely; `auto` covers it |
| `download libkey --login` | open a window to log in to the library | exit code 3, or first use |
| `download libkey --retry` | re-try recently failed paywalled rows | after a fix or a new subscription |
| `download list` | the manual remainder with links and filenames | when you're at a browser |
| `download seed` / `sweep` | baseline ~/Downloads / file hand-downloaded PDFs | before / after a manual session |
| `download status [--fix]` | ledger vs PDFs on disk | when something looks off |
| `download unavailable --pmid a,b [--reason …]` | mark articles you cannot get; the topic can then complete | after a manual session leaves true dead ends |
| `download list --unavailable` / `unavailable --undo --pmid a` | see what was marked, or put one back on the manual list | occasionally |
| `download bulk --only-oa` | open-access stage alone | rarely; `auto` covers it |
| `collect --pull` | ticks → ledger, without downloading | rarely; `auto` covers it |
| `queue next` / `find` / `status --md` / `review --md` | look at the queue and workbook | any time |
| `review check <review.md>` | print what a review file has ticked | debugging a tick |
| `library snapshot` | refresh the dashboard's view of PDFs on disk | after moving files by hand |
| `anzca refresh` | new or changed ANZCA documents online | occasionally |
| `aoa refresh --fetch` | Association of Anaesthetists guidelines + QRH into Resources | occasionally, then the Resources intake |
| `taxonomy export-csv` | regenerate the taxonomy CSV from the workbook | after workbook category edits |
