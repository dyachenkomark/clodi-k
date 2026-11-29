"""Запуск Claude из клодика: команда, ошибки входа и установки, обрезка ответа."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from clodick import agent
from clodick.core import plan
from clodick.core.tracker import Tracker
from clodick.storage.state import StateStore

CLI = Path("claude.exe")


def runner(stdout="", stderr="", code=0, seen=None):
    def run(args, **kwargs):
        if seen is not None:
            seen.update(args=args, **kwargs)
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)

    return run


def test_ask_passes_text_on_stdin_and_allows_only_clodick(tmp_path):
    seen = {}
    reply = agent.ask(
        "sort this", tmp_path / "agent", cli=CLI, run=runner("Added 2\ntasks.", seen=seen)
    )
    assert reply == "Added 2 tasks."
    args = seen["args"]
    assert args[:2] == ["claude.exe", "-p"]
    assert args[args.index("--tools") + 1] == ""  # встроенных инструментов нет
    assert args[args.index("--allowedTools") + 1] == "mcp__clodick"
    assert seen["input"] == "sort this" and seen["cwd"] == tmp_path / "agent"
    assert (tmp_path / "agent").is_dir()


def test_ask_explains_what_to_do_when_it_fails(tmp_path, monkeypatch):
    expired = runner("Failed to authenticate: OAuth session expired", code=1)
    with pytest.raises(agent.AgentError, match="/login"):
        agent.ask("x", tmp_path, cli=CLI, run=expired)
    with pytest.raises(agent.AgentError, match="Claude failed: boom"):
        agent.ask("x", tmp_path, cli=CLI, run=runner(stderr="boom", code=2))
    with pytest.raises(agent.AgentError, match="returned nothing"):
        agent.ask("x", tmp_path, cli=CLI, run=runner())

    def slow(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 300)

    with pytest.raises(agent.AgentError, match="5 minutes"):
        agent.ask("x", tmp_path, cli=CLI, run=slow)
    monkeypatch.setattr(agent, "find_cli", lambda: None)
    with pytest.raises(agent.AgentError, match="not installed"):
        agent.ask("x", tmp_path)


def test_long_reply_is_cut(tmp_path):
    reply = agent.ask("x", tmp_path, cli=CLI, run=runner("a" * 1000))
    assert len(reply) == agent.REPLY_LIMIT and reply.endswith("…")


def test_queue_order_skip_and_manual_choice(config, repo):
    tracker = Tracker(config, repo)
    state = StateStore(repo.conn)
    first = tracker.add_from_text("first")
    second = tracker.add_from_text("second")
    waiting = plan.queue(tracker, [])
    assert waiting[:2] == [first.key, second.key] and waiting[2] == "sport"  # привычки в конце
    assert plan.current_key(tracker, state, []) == first.key

    assert plan.skip_current(tracker, state, []) == second.key
    assert plan.current_key(tracker, state, []) == second.key
    assert plan.skip_current(tracker, state, []) == "sport"  # отложенные не возвращаются сразу

    plan.set_current(tracker, state, first.key)  # человек выбрал сам
    assert plan.current_key(tracker, state, []) == first.key
    tracker.mark_done(first.key)
    assert plan.current_key(tracker, state, []) == second.key  # сделал: следующее из очереди
    assert plan.is_habit(tracker, "sport") and not plan.is_habit(tracker, second.key)
