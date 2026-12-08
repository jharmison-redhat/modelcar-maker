"""CLI resolution of [models] config entries: repo_id, files, and tag ownership."""

import importlib
import json
from pathlib import Path

from typer.testing import CliRunner

cli_module = importlib.import_module("modelcar_maker.cli.cli")


runner = CliRunner()


class FakeSkopeo:
    def __init__(self, authfile=None, **kwargs):
        pass


class FakeBase:
    def __init__(self, **kwargs):
        self.path = Path("base")

    def pull(self):
        pass


class FakeModel:
    created: list[tuple[str, list[str]]] = []

    def __init__(self, repo_id, files):
        self.repo_id = repo_id
        self.path = Path(repo_id)
        type(self).created.append((repo_id, list(files)))

    def download(self, progress=True):
        return {"payload_files": 1, "payload_bytes": 1}

    def cleanup(self):
        pass


class FakeImage:
    created: list[dict] = []

    def __init__(self, base_image, model, registry, repository, tag=None, **kwargs):
        self.model = model
        self.tag = tag
        self.tagged_image = f"{registry}/{repository}:{tag if tag is not None else model.repo_id}"
        self.layout_dir = Path(model.repo_id)
        type(self).created.append({"repo_id": model.repo_id, "tag": tag})

    def exists_remote(self):
        return False

    def build(self):
        return {"files": 1, "layers": 1}

    def digest(self):
        return "sha256:local"

    def push(self):
        return "sha256:remote"

    def cleanup(self):
        pass


def configure(monkeypatch, models, entries=None):
    FakeModel.created = []
    FakeImage.created = []
    monkeypatch.setattr(cli_module, "Skopeo", FakeSkopeo)
    monkeypatch.setattr(cli_module, "BaseImage", FakeBase)
    monkeypatch.setattr(cli_module, "Model", FakeModel)
    monkeypatch.setattr(cli_module, "ModelcarImage", FakeImage)
    monkeypatch.setattr(cli_module.settings.models, "default", models)
    for key, value in (entries or {}).items():
        monkeypatch.setattr(cli_module.settings.models, key, value, raising=False)


def test_config_entry_resolves_repo_id_files_and_tag(monkeypatch):
    configure(
        monkeypatch,
        models=["alias"],
        entries={"alias": {"repo_id": "real/repo", "files": ["a.bin"], "tag": "entry-tag"}},
    )

    result = runner.invoke(cli_module.cli, ["--output", "json", "--no-push"])

    assert result.exit_code == 0
    assert FakeModel.created == [("real/repo", ["a.bin"])]
    assert FakeImage.created == [{"repo_id": "real/repo", "tag": "entry-tag"}]
    data = json.loads(result.stdout)
    assert data["results"][0]["repo_id"] == "real/repo"


def test_entry_without_tag_derives_tag_from_config_key(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": {"files": ["a.bin"]}})

    result = runner.invoke(cli_module.cli, ["--output", "json", "--no-push"])

    assert result.exit_code == 0
    assert FakeImage.created == [{"repo_id": "alias", "tag": "alias-modelcar"}]


def test_positional_repo_id_without_entry_lets_image_derive_tag(monkeypatch):
    configure(monkeypatch, models=[])

    result = runner.invoke(cli_module.cli, ["some/repo", "--output", "json", "--no-push"])

    assert result.exit_code == 0
    assert FakeModel.created == [("some/repo", [])]
    assert FakeImage.created == [{"repo_id": "some/repo", "tag": None}]


def test_mixed_case_default_entry_matches_config_entry(monkeypatch):
    configure(monkeypatch, models=["ALIAS"], entries={"alias": {"tag": "entry-tag"}})

    result = runner.invoke(cli_module.cli, ["--output", "json", "--no-push"])

    assert result.exit_code == 0
    assert FakeImage.created == [{"repo_id": "ALIAS", "tag": "entry-tag"}]


def test_tag_flag_wins_over_entry_tag(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": {"tag": "entry-tag"}})

    result = runner.invoke(cli_module.cli, ["--tag", "cli-tag", "--output", "json", "--no-push"])

    assert result.exit_code == 0
    assert FakeImage.created == [{"repo_id": "alias", "tag": "cli-tag"}]


def test_files_flag_wins_over_entry_files(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": {"files": ["a.bin"]}})

    result = runner.invoke(cli_module.cli, ["-f", "cli.bin", "--output", "json", "--no-push"])

    assert result.exit_code == 0
    assert FakeModel.created == [("alias", ["cli.bin"])]


def test_processing_message_shows_config_key(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": {"repo_id": "real/repo"}})

    result = runner.invoke(cli_module.cli, ["--no-push"])

    assert result.exit_code == 0
    assert "Processing alias" in result.stdout
    assert "Processing None" not in result.stdout


def test_unknown_entry_option_fails_at_invocation_before_any_model_runs(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": {"repos_id": "real/repo"}})

    result = runner.invoke(cli_module.cli, ["--output", "json", "--no-push"])

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["status"] == "failed"
    assert "repos_id" in data["error"]
    assert data["results"] == []
    assert FakeModel.created == []


def test_non_table_entry_fails_at_invocation(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": "oops"})

    result = runner.invoke(cli_module.cli, ["--output", "json", "--no-push"])

    assert result.exit_code == 1
    assert "must be a table" in json.loads(result.stdout)["error"]
    assert FakeModel.created == []


def test_model_entry_named_after_control_key_fails_at_invocation(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"cleanup": {"files": []}})

    result = runner.invoke(cli_module.cli, ["--output", "json", "--no-push"])

    assert result.exit_code == 1
    assert "reserved" in json.loads(result.stdout)["error"]
    assert FakeModel.created == []


def test_section_validation_runs_for_positional_invocations_too(monkeypatch):
    configure(monkeypatch, models=[], entries={"broken": {"typo": True}})

    result = runner.invoke(cli_module.cli, ["some/repo", "--output", "json", "--no-push"])

    assert result.exit_code == 1
    assert "typo" in json.loads(result.stdout)["error"]
    assert FakeModel.created == []


def test_validation_error_in_text_mode_exits_as_bad_parameter(monkeypatch):
    configure(monkeypatch, models=["alias"], entries={"alias": {"repos_id": "x"}})

    result = runner.invoke(cli_module.cli, ["--no-push"])

    assert result.exit_code == 2
    assert "repos_id" in result.stderr
