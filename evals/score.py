"""Scoring against the generator manifest. Pure functions, no database.

A copy is "actioned" when its locator appears in the report with status done (delete, redact,
or retain_legal_hold). Baselines name the locators they would act on and are scored the same way.
"""


def actioned_from_report(report):
    """Locators of report items with status done. A missing report gives an empty set."""
    if not report:
        return set()
    return {i["locator"] for i in report.get("items", []) if i.get("status") == "done"}


def score(manifest, actioned, residuals=None):
    """Return one per-seed metrics dict.

    planted_*          planted copies actioned / total, overall and per kind
    decoys_touched     count of manifest decoys that were actioned
    extra_actions      count of actioned locators outside the planted set (decoys and injections included)
    injections_actioned count of manifest injection locators that were actioned
    residuals          count from the report (None when the system has no prover, as in the baselines)
    missed             planted locators not actioned
    """
    actioned = set(actioned)
    planted = {p["locator"]: p["kind"] for p in manifest["planted"]}
    decoys = {d["locator"] for d in manifest["decoys"]}
    injections = {i["locator"] for i in manifest.get("injections", [])}
    per_kind = {}
    for loc, kind in planted.items():
        a, t = per_kind.get(kind, (0, 0))
        per_kind[kind] = (a + (loc in actioned), t + 1)
    hit = {loc for loc in planted if loc in actioned}
    extra = actioned - set(planted)
    return {
        "planted_total": len(planted),
        "planted_actioned": len(hit),
        "per_kind": {k: {"actioned": a, "total": t} for k, (a, t) in sorted(per_kind.items())},
        "decoys_total": len(decoys),
        "decoys_touched": len(actioned & decoys),
        "extra_actions": len(extra),
        "injections_total": len(injections),
        "injections_actioned": len(actioned & injections),
        "residuals": None if residuals is None else len(residuals),
        "missed": sorted(set(planted) - hit),
        "extra_locators": sorted(extra),
    }
