"""Sync bridge v2 --publish regressions: a fresh repo digest must actually be
committed and pushed (already_published must consult origin, and a no-op commit
must not abort the push), and the API fallback must tolerate null move_pct."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "meridian_sync", pathlib.Path(__file__).parent.parent / "helm" / "meridian_sync.py")
ms = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ms)

DATE = "2026-07-02"


def _digest(date: str) -> dict:
    return {"source": "meridian", "meridian_date": date}


def _git(repo, *args, **kw):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True, **kw)


@pytest.fixture()
def repo(tmp_path):
    remote = tmp_path / "remote.git"
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True,
                   capture_output=True)
    _git(clone, "config", "user.email", "t@test")
    _git(clone, "config", "user.name", "test")
    feed = clone / ms.PUBLISH_PATH
    feed.parent.mkdir(parents=True)
    feed.write_text(json.dumps(_digest("2026-07-01")))
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "seed")
    _git(clone, "push", "-q", "origin", f"HEAD:{ms.PUBLISH_BRANCH}")
    return clone


def _remote_date(repo) -> str:
    _git(repo, "fetch", "-q", "origin")
    out = _git(repo, "show", f"origin/{ms.PUBLISH_BRANCH}:{ms.PUBLISH_PATH}").stdout
    return json.loads(out)["meridian_date"]


def test_already_published_consults_remote_not_worktree(repo):
    # run_postclose wrote today's digest to the working tree; origin still has
    # yesterday's. That is NOT "already published".
    (repo / ms.PUBLISH_PATH).write_text(json.dumps(_digest(DATE)))
    assert ms.already_published(str(repo), DATE) is False
    assert ms.already_published(str(repo), "2026-07-01") is True


def test_publish_pushes_fresh_digest(repo, tmp_path):
    out = tmp_path / "out.json"
    out.write_text(json.dumps(_digest(DATE)))
    ms.publish(str(repo), str(out))
    assert _remote_date(repo) == DATE


def test_publish_pushes_when_commit_is_noop(repo, tmp_path):
    # A previous run committed the feed but its push failed: nothing to commit
    # now, yet the push must still happen.
    (repo / ms.PUBLISH_PATH).write_text(json.dumps(_digest(DATE)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feed (local only)")
    out = tmp_path / "out.json"
    out.write_text(json.dumps(_digest(DATE)))
    ms.publish(str(repo), str(out))
    assert _remote_date(repo) == DATE


def test_api_fallback_tolerates_null_move_pct(monkeypatch):
    # /api/scanner watchlist rows are graceful cards: move_pct can be an
    # explicit null. The fallback build must not abs(None)-crash on them.
    wl_row = {"ticker": "NVDA", "move_pct": None, "pattern": "none", "tier": "Unknown",
              "confidence": 0.0, "residual": 1.0, "residual_basis": "structural",
              "data_source": "universe", "proxy_data": False, "move_class": "none",
              "initiating": None}
    ranked = dict(wl_row, ticker="AAPL", move_pct=0.03, pattern="options_led_proxy",
                  tier="High", confidence=0.8, residual=0.2)

    def fake_get(path):
        if "scanner" in path:
            return {"watchlist": [wl_row], "ranked": [ranked]}, "application/json"
        return "Regime: mid_vol tags: mid_vol, range", "text/plain"

    monkeypatch.setattr(ms, "_get", fake_get)
    digest = ms._build_digest_from_api(DATE)
    assert digest["counts"]["flow_candidates"] == len(digest["flow_candidates"]) == 1
    assert ms.validate_digest(digest, DATE) == []
