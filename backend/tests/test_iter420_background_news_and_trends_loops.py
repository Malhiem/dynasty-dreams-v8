"""The player trends and injury news workers wait before their first pass, repeat on their interval, and back off after a failed pass."""
import asyncio

import pytest

from services import injury_news_scraper, player_trends_aggregator


def drive(monkeypatch, loop_coroutine_factory, target_module, worker_name, failures):
    """Run a worker loop with a recording sleep; the pass named in `failures` raises and the loop is cancelled after four sleeps."""
    sleeps, passes = [], []

    async def fake_pass(*args, **kwargs):
        passes.append(1)
        if len(passes) in failures:
            raise RuntimeError("feed unavailable")

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 5:
            raise asyncio.CancelledError()

    monkeypatch.setattr(target_module, worker_name, fake_pass)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(loop_coroutine_factory())
    return sleeps, len(passes)


def test_the_player_trends_worker_waits_a_minute_then_repeats_and_backs_off_for_five_minutes_after_a_failure(monkeypatch):
    sleeps, passes = drive(monkeypatch, lambda: player_trends_aggregator.player_trends_loop(object(), interval_sec=900),
                           player_trends_aggregator, "aggregate_player_trends_once", failures={2})
    assert sleeps == [60, 900, 300, 900, 900] and passes == 4


def test_the_injury_news_worker_waits_two_minutes_then_repeats_and_backs_off_for_five_minutes_after_a_failure(monkeypatch):
    sleeps, passes = drive(monkeypatch, lambda: injury_news_scraper.injury_news_loop(object(), create_notification=None, interval_sec=600),
                           injury_news_scraper, "scrape_news_and_dispatch", failures={2})
    assert sleeps == [120, 600, 300, 600, 600] and passes == 4


def test_a_shutdown_during_a_pass_is_not_swallowed(monkeypatch):
    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(player_trends_aggregator, "aggregate_player_trends_once", cancelled)
    monkeypatch.setattr(injury_news_scraper, "scrape_news_and_dispatch", cancelled)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(player_trends_aggregator.player_trends_loop(object()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(injury_news_scraper.injury_news_loop(object(), create_notification=None))
