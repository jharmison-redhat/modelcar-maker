"""Resolution and validation of the [models] config section."""

import pytest
from dynaconf import Dynaconf

from modelcar_maker.util import ModelEntry
from modelcar_maker.util import resolve_model_entries
from modelcar_maker.util import resolve_model_entry
from modelcar_maker.util import validate_models_section


def make_settings(tmp_path, config: str) -> Dynaconf:
    path = tmp_path / "config.toml"
    path.write_text(config)
    return Dynaconf(
        envvar_prefix="MODELCAR_MAKER_PROBE",
        core_loaders=["TOML"],
        settings_files=[str(path)],
        load_dotenv=False,
    )


def test_resolve_entry_defaults_repo_id_files_and_tag_from_key(tmp_path):
    settings = make_settings(tmp_path, '[models]\n"org/model" = { }\n')

    entry = resolve_model_entry(settings.models, "org/model")

    assert entry == ModelEntry(key="org/model", repo_id="org/model", files=[], tag="org--model-modelcar")


def test_resolve_entry_honors_repo_id_files_and_tag(tmp_path):
    settings = make_settings(
        tmp_path,
        '[models]\nalias = { repo_id = "real/repo", files = ["a.bin", "b.bin"], tag = "custom" }\n',
    )

    entry = resolve_model_entry(settings.models, "alias")

    assert entry == ModelEntry(key="alias", repo_id="real/repo", files=["a.bin", "b.bin"], tag="custom")


def test_resolve_entry_without_config_entry_keeps_repo_id_identity_and_unowned_tag(tmp_path):
    settings = make_settings(tmp_path, "[models]\n")

    entry = resolve_model_entry(settings.models, "some/model")

    assert entry == ModelEntry(key="some/model", repo_id="some/model", files=[], tag=None)


def test_resolve_entry_matches_config_keys_and_options_case_insensitively(tmp_path):
    settings = make_settings(
        tmp_path,
        '[models]\n"Org/Model.Name" = { REPO_ID = "real/repo", files = ["m.safetensors"] }\n',
    )

    entry = resolve_model_entry(settings.models, "ORG/MODEL.NAME")

    assert entry.repo_id == "real/repo"
    assert entry.files == ["m.safetensors"]
    assert entry.tag == "org--model_name-modelcar"


def test_resolve_entries_resolves_each_requested_key(tmp_path):
    settings = make_settings(tmp_path, '[models]\nalias = { repo_id = "real/repo", tag = "t" }\n')

    entries = resolve_model_entries(settings.models, ["alias", "other/model"])

    assert entries["alias"].repo_id == "real/repo"
    assert entries["other/model"] == ModelEntry(key="other/model", repo_id="other/model", files=[], tag=None)


def test_resolve_entries_validates_whole_section_even_for_unrelated_keys(tmp_path):
    settings = make_settings(tmp_path, "[models]\nok = { }\nbroken = { typo = true }\n")

    with pytest.raises(ValueError, match="typo"):
        resolve_model_entries(settings.models, ["ok"])


def test_resolve_rejects_requested_control_key_names(tmp_path):
    settings = make_settings(tmp_path, "[models]\n")

    for key in ("default", "cleanup", "Default", "CLEANUP"):
        with pytest.raises(ValueError, match="reserved"):
            resolve_model_entry(settings.models, key)


def test_validate_rejects_non_table_entries(tmp_path):
    settings = make_settings(tmp_path, '[models]\nbroken = "oops"\n')

    with pytest.raises(ValueError, match="must be a table"):
        validate_models_section(settings.models)


def test_validate_rejects_unknown_entry_options(tmp_path):
    settings = make_settings(tmp_path, '[models]\nentry = { repos_id = "x" }\n')

    with pytest.raises(ValueError, match="repos_id"):
        validate_models_section(settings.models)


def test_validate_rejects_model_entries_named_after_control_keys(tmp_path):
    settings = make_settings(tmp_path, "[models]\n[models.default]\nfiles = []\n")

    with pytest.raises(ValueError, match="reserved"):
        validate_models_section(settings.models)


def test_validate_rejects_mixed_case_control_key_entry_names(tmp_path):
    settings = make_settings(tmp_path, '[models]\n[models."Cleanup"]\nfiles = []\n')

    with pytest.raises(ValueError, match="reserved"):
        validate_models_section(settings.models)


@pytest.mark.parametrize(
    "option,option_name",
    [
        ("repo_id = 5", "repo_id"),
        ("tag = 7", "tag"),
        ('files = "model.bin"', "files"),
        ("files = [1]", "files"),
    ],
)
def test_validate_rejects_wrongly_typed_entry_options(tmp_path, option, option_name):
    settings = make_settings(tmp_path, f"[models]\nentry = {{ {option} }}\n")

    with pytest.raises(ValueError, match=option_name):
        validate_models_section(settings.models)
