# Dashboard

A phone- and desktop-friendly view of the literature pipeline, published to GitHub
Pages at **https://mitch-deck.github.io/AnaesthetiC-Research-Assistant/**.

The published page is an empty static shell. Everything it shows is read **live** from
the two private repos through the GitHub REST API with a token stored only in your
browser, and ticks / "Done reviewing" are written straight back to `reviews/*.md` as
commits — so nothing clinical is ever published, there is no build step, and
`python3 -m pipeline collect --pull` picks the dashboard's ticks up unchanged.

## One-time setup per device

1. Create a **fine-grained personal access token** with this pre-filled form (name,
   90-day expiry and Contents read/write already set):
   https://github.com/settings/personal-access-tokens/new?name=Anaesthetic+Research+dashboard&expires_in=90&contents=write
   - Repository access: *Only select repositories* → `AnaesthetiC-Research-Assistant`
     and `Anaesthetic-Brain` (this cannot be pre-filled).
   - Permissions are per token, so Contents write also applies to Anaesthetic-Brain;
     the dashboard never writes there. Metadata → Read is added automatically.
   - When the token lapses the dashboard shows a 401 and asks for a new one.
   Tokens cannot be created through the API, so this step is always by hand.
2. Open the dashboard, paste the token when asked. It is kept in `localStorage` on
   `mitch-deck.github.io` (shared by every GitHub Pages site of the account — currently
   only the RemiRecall demo). *Settings → Forget token* removes it.

## What it reads

| Source | Repo | Used for |
|---|---|---|
| `state/workbook_snapshot.json` | research | every topic (the workbook itself is not on GitHub) |
| `state/progress.json` | research | pipeline status per topic |
| `state/selections.jsonl` | research | the download ledger (ticked → pending / manual / downloaded / filed; `unavailable` = confirmed not obtainable, shown per topic under *Not obtainable* and never counted as wanted) |
| `state/library_snapshot.json` | research | PDFs actually on disk in Resources (`python3 -m pipeline library snapshot`; refreshed by `download bulk/sweep/status` and `collect`) |
| `reviews/**.md` | research | the review you tick (fetched for topics not yet collected, and on the topic page) |
| `runs/**/candidates.json` | research | full abstracts, on demand |
| `Medical Research/**/SUMMARY.md`, `extracted/**`, `catalogue/catalogue.json` | Anaesthetic-Brain | what has been collected and catalogued |

Reads go through the git trees + blobs API: one tree request per repo per load (ETag,
so unchanged trees cost nothing), then only blobs whose sha changed. Blob bodies are
cached by sha in the browser's Cache Storage.

## What it writes

Only `reviews/<domain>/<Category>/<Item>.md` in the research repo:

- a tick toggles the `[ ]` / `[x]` on that article's line and nothing else;
- **Done reviewing** sets `reviewed: <timestamp>` in the front matter.

Edits are batched for a couple of seconds into one commit per review
(`dashboard: <Item> — tick 2, untick 1, reviewed`). A conflict with a concurrent push
is retried against the fresh file. Then, on the Mac: `python3 -m pipeline collect --pull`
→ `download bulk` as usual.

## Status per topic (derived)

`error` / `skipped` (progress) → `downloaded` (everything wanted is filed or on disk)
→ `downloading` (some wanted PDFs still pending/manual; `unavailable` rows are not wanted) → `collected` → `reviewed`
(`reviewed:` set, nothing ticked) → `searched` (review exists, awaiting you) → `pending`.

## Developing

```bash
cd dashboard && python3 -m http.server 8000     # http://localhost:8000/ and /selftest.html
```

No build, no dependencies, no CDN. `selftest.html` exercises the review parser and the
tick editor against a synthetic review. Deployed by `.github/workflows/dashboard.yml`
on every push to `main` that touches `dashboard/`.
