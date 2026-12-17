"""Source tiers are decided by journal membership, never by the agent.

A = config/journals.json tiers.A (the 14 curated anaesthesia journals)
B = tiers.B (approved high-impact general medical / surgical / critical-care titles)
C = ANZCA documents (assigned by tierc.py, not here)
other = anything else (guideline strand, seeds, agent-nominated journals)
"""


def _norm_journal(name):
    return " ".join((name or "").lower().replace(".", " ").split())


class TierIndex:
    def __init__(self, journals_cfg):
        self.tiers = {}
        self.by_norm = {}
        for tier, entries in (journals_cfg.get("tiers") or {}).items():
            names = []
            for e in entries:
                nlm = e.get("nlm", "").strip()
                if not nlm:
                    continue
                names.append(nlm)
                self.by_norm[_norm_journal(nlm)] = tier
            self.tiers[tier] = names

    def journals(self, tier):
        return list(self.tiers.get(tier, []))

    def tier_of(self, journal):
        return self.by_norm.get(_norm_journal(journal), "other")

    def is_known(self, journal):
        return _norm_journal(journal) in self.by_norm


def parse_journal_list(text):
    return [j.strip() for j in (text or "").split(",") if j.strip()]


def dedupe_journals(base, extra):
    seen = {_norm_journal(j) for j in base}
    out = list(base)
    for j in extra:
        if _norm_journal(j) not in seen:
            out.append(j)
            seen.add(_norm_journal(j))
    return out
