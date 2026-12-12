"""Pins the CC_LANGFUSE_TRACE_NAME template: it renders from the turn's cwd
and branch, names the main repository from inside a worktree, and never
fails to render, whatever the template holds."""

import subprocess
from pathlib import Path
from typing import Any

import pytest


def a_turn(hook_module: Any, read_fixture_jsonl: Any, fixture_transcript_path: Any,
           cwd: str, branch: str = "") -> Any:
    turn = hook_module.build_turns(read_fixture_jsonl(fixture_transcript_path("simple_turn")))[0]
    turn.user_msg["cwd"] = cwd
    if branch:
        turn.user_msg["gitBranch"] = branch
    else:
        turn.user_msg.pop("gitBranch", None)
    return turn


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo_with_worktree(tmp_path: Path) -> tuple:
    main = tmp_path / "myrepo"
    main.mkdir()
    git("init", "-q", "-b", "main", cwd=main)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
        "--allow-empty", "-m", "init", cwd=main)
    worktree = tmp_path / "myrepo-feature"
    git("worktree", "add", "-q", "-b", "feature", str(worktree), cwd=main)
    return main, worktree


def test_no_template_keeps_the_default_name(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, tmp_path
):
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(tmp_path))

    assert hook_module.get_trace_name(turn) == "Claude Code Turn"


def test_the_main_checkout_renders_repo_and_branch(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, repo_with_worktree
):
    main, _ = repo_with_worktree
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{repo}@{branch}[{worktree}] cc")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(main), "main")

    assert hook_module.get_trace_name(turn) == "myrepo@main[] cc"


def test_a_worktree_names_the_main_repository(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, repo_with_worktree
):
    _, worktree = repo_with_worktree
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{repo}|{worktree}|{project}|{branch}")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(worktree), "feature")

    assert hook_module.get_trace_name(turn) == "myrepo|myrepo-feature|myrepo-feature|feature"


def test_a_subdirectory_still_names_the_repository(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, repo_with_worktree
):
    main, _ = repo_with_worktree
    sub = main / "pkg"
    sub.mkdir()
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{repo}/{project}")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(sub))

    assert hook_module.get_trace_name(turn) == "myrepo/pkg"


def test_outside_git_the_repo_falls_back_to_the_folder(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, tmp_path
):
    plain = tmp_path / "notes"
    plain.mkdir()
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{repo}:{branch}:{unknown}")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(plain))

    assert hook_module.get_trace_name(turn) == "notes::"


def test_a_template_that_renders_empty_keeps_the_default_name(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, tmp_path
):
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{branch}")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(tmp_path))

    assert hook_module.get_trace_name(turn) == "Claude Code Turn"


@pytest.mark.parametrize("template", ["{repo", "{repo.x}", "{repo[0]}", "{repo[x]}", "{0}", "{repo:{branch}}", "{repo.__class__}"])
def test_odd_templates_render_without_failing(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, repo_with_worktree, template
):
    main, _ = repo_with_worktree
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", template)
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(main), "main")

    name = hook_module.get_trace_name(turn)

    assert isinstance(name, str) and name
    assert "<class" not in name


def test_a_submodule_is_not_reported_as_a_worktree(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, repo_with_worktree, tmp_path
):
    main, _ = repo_with_worktree
    git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(main), "vendored", cwd=main)
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{repo}[{worktree}]")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(main / "vendored"))

    assert hook_module.get_trace_name(turn) == "vendored[]"


def test_a_worktree_of_a_bare_repository_drops_the_git_suffix(
    hook_module, monkeypatch, read_fixture_jsonl, fixture_transcript_path, repo_with_worktree, tmp_path
):
    main, _ = repo_with_worktree
    bare = tmp_path / "shared.git"
    git("clone", "-q", "--bare", str(main), str(bare), cwd=tmp_path)
    worktree = tmp_path / "shared-wt"
    git("worktree", "add", "-q", str(worktree), "main", cwd=bare)
    monkeypatch.setattr(hook_module, "TRACE_NAME_TEMPLATE", "{repo}[{worktree}]")
    turn = a_turn(hook_module, read_fixture_jsonl, fixture_transcript_path, str(worktree))

    assert hook_module.get_trace_name(turn) == "shared[shared-wt]"
