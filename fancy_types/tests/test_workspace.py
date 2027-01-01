"""The workspace: a folder per result, named for its recipe's hash."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fancy_types._core", reason="scripts/build_core")

from fancy_types.workspace import (  # noqa: E402
    HASH_LENGTH,
    WORKSPACE_FOLDER,
    WORKSPACE_VARIABLE,
    check_purpose,
    find_repo_base,
    main,
    recipe_key,
    workspace_name,
    workspace_of,
    workspace_root,
)


@pytest.fixture
def no_workspace_variable(monkeypatch):
    monkeypatch.delenv(WORKSPACE_VARIABLE, raising=False)


# region: the root


def test_the_variable_names_the_root(monkeypatch, tmp_path):
    monkeypatch.setenv(WORKSPACE_VARIABLE, str(tmp_path / "mine"))
    assert workspace_root(tmp_path / "elsewhere") == tmp_path / "mine"


def test_the_variable_may_be_relative_or_use_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(WORKSPACE_VARIABLE, "rel")
    assert workspace_root() == tmp_path / "rel"
    monkeypatch.setenv(WORKSPACE_VARIABLE, "~/ws")
    assert workspace_root() == Path.home() / "ws"


def test_an_empty_variable_is_unset(monkeypatch, tmp_path):
    monkeypatch.setenv(WORKSPACE_VARIABLE, "")
    assert workspace_root(tmp_path) == tmp_path / WORKSPACE_FOLDER


def test_unset_it_is_at_the_repository_base(no_workspace_variable, tmp_path):
    (tmp_path / ".git").mkdir()
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    assert workspace_root(deep) == tmp_path / WORKSPACE_FOLDER


def test_a_git_file_marks_a_base_too(no_workspace_variable, tmp_path):
    # A worktree or a submodule has a .git file, not a folder.
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".git").write_text("gitdir: elsewhere")
    (tmp_path / ".git").mkdir()
    assert find_repo_base(tmp_path / "sub") == tmp_path / "sub"


def test_outside_a_repository_it_is_at_the_start(no_workspace_variable, tmp_path):
    if find_repo_base(tmp_path) is not None:
        pytest.skip("the temporary folder is inside a repository")
    assert find_repo_base(tmp_path) is None
    assert workspace_root(tmp_path) == tmp_path / WORKSPACE_FOLDER


def test_nothing_is_made(no_workspace_variable, tmp_path):
    workspace_of("a", [], workspace_root(tmp_path))
    assert list(tmp_path.iterdir()) == []


# endregion

# region: names


def test_the_same_recipe_the_same_folder(tmp_path):
    one = workspace_of("star_seed_run", {"seed": 3, "name": "you"}, tmp_path)
    two = workspace_of("star_seed_run", {"name": "you", "seed": 3}, tmp_path)
    assert one == two
    assert one.parent == tmp_path


def test_another_recipe_another_folder(tmp_path):
    recipes = [{"seed": 3}, {"seed": 4}, {"seed": 3.0}, [3], "3", 3, None, []]
    names = {workspace_name("run", r) for r in recipes}
    assert len(names) == len(recipes)


def test_the_purpose_is_in_the_name_not_the_key():
    assert workspace_name("a", [1]) != workspace_name("b", [1])
    assert workspace_name("a", [1]).endswith(recipe_key([1]))


def test_a_name_is_purpose_underscore_key():
    name = workspace_name("ff_copy", ["x"])
    purpose, _, key = name.rpartition("_")
    assert purpose == "ff_copy"
    assert len(key) == HASH_LENGTH
    assert all(c in "0123456789abcdef" for c in key)


@pytest.mark.parametrize(
    "purpose", ["", "A", "1run", "_run", "run-it", "a/b", "..", "a b", "é"]
)
def test_a_purpose_is_snake_case(purpose):
    with pytest.raises(ValueError):
        check_purpose(purpose)
    with pytest.raises(ValueError):
        workspace_name(purpose, [])


@pytest.mark.parametrize("purpose", ["a", "ff_copy", "run2", "a_"])
def test_snake_case_purposes_pass(purpose):
    assert check_purpose(purpose) == purpose


def test_a_recipe_that_is_not_json_is_refused():
    with pytest.raises((TypeError, ValueError)):
        recipe_key({1: "not a string key"})
    with pytest.raises(ValueError):
        recipe_key(float("nan"))
    with pytest.raises(TypeError):
        recipe_key(object())


def test_a_large_recipe_is_fine():
    assert len(recipe_key(["x" * 1000] * 1000)) == HASH_LENGTH


# endregion

# region: the command


def test_the_command_prints_the_folder(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(WORKSPACE_VARIABLE, str(tmp_path))
    assert main(["pedigree_tour", "a", "b"]) == 0
    assert capsys.readouterr().out.strip() == str(
        workspace_of("pedigree_tour", ["a", "b"], tmp_path)
    )


def test_the_command_needs_a_purpose(capsys):
    assert main([]) == 1
    assert "usage" in capsys.readouterr().err


def test_the_command_refuses_a_bad_purpose(capsys):
    assert main(["Bad"]) == 1
    assert "snake_case" in capsys.readouterr().err


def test_the_command_runs_as_a_module(monkeypatch, tmp_path):
    monkeypatch.setenv(WORKSPACE_VARIABLE, str(tmp_path))
    done = subprocess.run(
        [sys.executable, "-m", "fancy_types.workspace", "run"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(workspace_of("run", [], tmp_path))


# endregion

# region: performance


@pytest.mark.performance
def test_naming_is_fast():
    start = time.perf_counter()
    for i in range(10_000):
        workspace_name("run", {"seed": i, "name": "you"})
    assert time.perf_counter() - start < 1.0


# endregion
