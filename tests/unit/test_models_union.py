"""Config-wide union of [models] file selections per resolved repo."""

import pytest
from dynaconf import Dynaconf

from modelcar_maker.util import RepoUnion
from modelcar_maker.util import compute_repo_unions


def make_settings(tmp_path, config: str) -> Dynaconf:
    path = tmp_path / "config.toml"
    path.write_text(config)
    return Dynaconf(
        envvar_prefix="MODELCAR_MAKER_PROBE_UNION",
        core_loaders=["TOML"],
        settings_files=[str(path)],
        load_dotenv=False,
    )


def test_union_of_selections_across_entries_sharing_a_repo():
    models = {
        "one": {"repo_id": "real/repo", "files": ["a.bin", "c.bin"]},
        "two": {"repo_id": "real/repo", "files": ["b.bin"]},
    }

    unions = compute_repo_unions(models)

    assert unions == {"real--repo": RepoUnion(files=frozenset({"a.bin", "b.bin", "c.bin"}))}


def test_whole_repo_entry_makes_union_full():
    models = {
        "selected": {"repo_id": "real/repo", "files": ["a.bin"]},
        "everything": {"repo_id": "real/repo"},
    }

    unions = compute_repo_unions(models)

    assert unions == {"real--repo": RepoUnion(full=True)}


def test_whole_repo_entry_after_full_union_keeps_full_marker():
    models = {
        "everything": {"repo_id": "real/repo"},
        "selected": {"repo_id": "real/repo", "files": ["a.bin"]},
    }

    unions = compute_repo_unions(models)

    assert unions == {"real--repo": RepoUnion(full=True)}


def test_distinct_repos_get_distinct_unions():
    models = {
        "one": {"repo_id": "real/one", "files": ["a.bin"]},
        "two": {"repo_id": "real/two", "files": ["b.bin"]},
    }

    unions = compute_repo_unions(models)

    assert unions == {
        "real--one": RepoUnion(files=frozenset({"a.bin"})),
        "real--two": RepoUnion(files=frozenset({"b.bin"})),
    }


def test_case_differing_repo_ids_share_one_union():
    models = {
        "one": {"repo_id": "org/Model", "files": ["a.bin"]},
        "two": {"repo_id": "org/model", "files": ["b.bin"]},
    }

    unions = compute_repo_unions(models)

    assert unions == {"org--model": RepoUnion(files=frozenset({"a.bin", "b.bin"}))}


def test_control_keys_are_skipped():
    models = {
        "default": ["one"],
        "cleanup": True,
        "one": {"repo_id": "real/repo", "files": ["a.bin"]},
    }

    unions = compute_repo_unions(models)

    assert unions == {"real--repo": RepoUnion(files=frozenset({"a.bin"}))}


def test_entry_without_repo_id_groups_under_its_own_key():
    models = {"own-key": {"files": ["a.bin"]}}

    unions = compute_repo_unions(models)

    assert unions == {"own-key": RepoUnion(files=frozenset({"a.bin"}))}


def test_repos_without_config_entries_are_absent():
    unions = compute_repo_unions({})

    assert unions == {}


def test_invalid_entry_raises():
    with pytest.raises(ValueError, match="must be a table"):
        compute_repo_unions({"alias": "oops"})


def test_computes_unions_from_a_dynaconf_models_section(tmp_path):
    settings = make_settings(
        tmp_path,
        '[models]\none = { repo_id = "real/repo", files = ["a.bin"] }\ntwo = { repo_id = "real/repo", files = ["b.bin"] }\n',
    )

    unions = compute_repo_unions(settings.models)

    assert unions == {"real--repo": RepoUnion(files=frozenset({"a.bin", "b.bin"}))}
