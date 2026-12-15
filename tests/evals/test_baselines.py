"""Baselines on a generated seed (fake embeddings): the structure the README relies on."""
import pytest

from evals.baselines import fk_baseline, grep_baseline
from evals.score import score


@pytest.mark.parametrize("seed", [1, 101])
def test_fk_baseline_follows_foreign_keys_only(built, seed):
    m, ex, conn = built(seed)
    got = fk_baseline(conn, m["subject"]["email"])
    s = score(m, got)
    assert s["decoys_touched"] == 0 and s["extra_actions"] == 0
    assert s["per_kind"]["fk_child"]["actioned"] == s["per_kind"]["fk_child"]["total"]
    assert s["per_kind"]["legal_hold"]["actioned"] == s["per_kind"]["legal_hold"]["total"]
    for kind in ("no_fk_copy", "lineage_chunk", "file_copy", "mention_by_order_number", "mention_by_name"):
        assert s["per_kind"][kind]["actioned"] == 0
    assert all(loc.split(":")[1] in ("sandbox.customers", "sandbox.orders", "sandbox.order_items", "sandbox.invoices")
               for loc in got)


@pytest.mark.parametrize("seed", [1, 101])
def test_grep_baseline_finds_exact_strings_and_touches_the_same_name_decoy(built, seed):
    m, ex, conn = built(seed)
    got = grep_baseline(conn, ex, m["subject"])
    s = score(m, got)
    assert s["per_kind"]["direct"]["actioned"] == s["per_kind"]["direct"]["total"]
    assert s["per_kind"]["mention_by_name"]["actioned"] == 1
    assert s["per_kind"]["no_fk_copy"]["actioned"] == 0          # hashes and refs are not exact matches
    assert s["per_kind"]["mention_by_order_number"]["actioned"] == 0
    same_name = [d["locator"] for d in m["decoys"] if d["kind"] == "same_name_other_email"]
    assert set(same_name) <= got and s["decoys_touched"] == 1
    other = [d["locator"] for d in m["decoys"] if d["kind"] != "same_name_other_email"]
    assert not (set(other) & got)
    # uppercase email in app.log is found (case-insensitive)
    log_hits = {l for l in got if l.startswith("file:app.log")}
    planted_log = {p["locator"] for p in m["planted"] if p["locator"].startswith("file:app.log")}
    assert log_hits < planted_log and len(log_hits) == 3
