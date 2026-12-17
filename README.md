# Anaesthetic Research — literature pipeline v2

> **This is a public copy, shared for reuse under the MIT licence (see `LICENSE`).**
> Take it, rename it and change it as you like. To run it as your own you will need to:
>
> - put your own contact email in `config/pipeline.json` → `email` (or set `UNPAYWALL_EMAIL`);
>   the open-access lookups (Unpaywall, OpenAlex, Crossref) use it and Unpaywall is skipped without it;
> - move `Directory.xlsx` (included here: the topic directory of medical conditions,
>   procedures and complications, one row per topic) one level up to `../Directory.xlsx`,
>   where the pipeline expects it, or change `workbook` in `config/pipeline.json`.
>   `anzca-taxonomy-concise.csv` is the same directory as a readable CSV snapshot;
> - provide a library folder at `../Resources` (`resources_root` in `config/pipeline.json`),
>   which this repo writes into but does not contain. No article PDFs are included here;
> - point the dashboard at your own repositories in `dashboard/js/gh.js` (`REPOS`), and update
>   the Pages URLs mentioned in the docs and `.github/workflows/dashboard.yml`;
> - use your own library access: `libkey_library_id` and the EZproxy settings in
>   `config/pipeline.json` are for the ANZCA library.
>
> `runs/`, `reviews/` and `state/` hold the original author's searches and selections for 20
> topics, kept as worked examples. `state/progress.json` marks those topics as downloaded
> although the PDFs are not here; clear those three folders to start from a clean slate.

Three Claude Code agents (conditions / procedures / complications) plus a stdlib-only
Python package (`python3 -m pipeline …`) that search PubMed and the ANZCA documents in
Resources for every topic in `../Directory.xlsx`, render a per-search review file you tick,
and download the selected PDFs into `../Resources/Medical Research/…` — open access
directly, paywalled ones through LibKey and the ANZCA library proxy in your own browser
session (`download auto` does the whole post-review run).

Day-to-day instructions for the user: `USER-GUIDE.md` (what to ask Claude, what to run).
Start with `CLAUDE.md` (architecture, commands, data contracts) and
`.claude/skills/literature-pipeline/SKILL.md` (the agent protocol). Tests:
`python3 -m unittest discover -s tests -t .`
