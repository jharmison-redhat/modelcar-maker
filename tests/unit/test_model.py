import logging
import os
import shutil
from pathlib import Path

import pytest

import modelcar_maker.model.model as model_module
from modelcar_maker.model import Model
from modelcar_maker.model.model import reconcile_model_files

SHA = "a" * 40


class FakeApi:
    def model_info(self, repo_id: str):
        return type("Info", (), {"sha": SHA})()

    def list_repo_files(self, repo_id: str, revision: str) -> list[str]:
        assert revision == SHA
        return ["README.md", "weights/model.bin"]


def fake_download_recording(downloads: list[str]):
    def download(*, repo_id, revision, local_dir, filename, cache_dir, tqdm_class):
        downloads.append(filename)
        target = Path(local_dir) / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("new")
        metadata = Path(local_dir) / ".cache" / "huggingface" / "download" / Path(filename).parent
        metadata.mkdir(parents=True, exist_ok=True)
        (metadata / f"{Path(filename).name}.metadata").write_text(f"{revision}\netag\n")
        return str(target)

    return download


def make_fake_api(listing: list[str]):
    class ListingApi:
        def model_info(self, repo_id: str):
            return type("Info", (), {"sha": SHA})()

        def list_repo_files(self, repo_id: str, revision: str) -> list[str]:
            assert revision == SHA
            return list(listing)

    return ListingApi


def test_reconcile_prunes_stale_payload_and_unselected_metadata(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    (stage / "weights").mkdir(parents=True)
    (stage / "weights" / "model.bin").write_text("selected")
    (stage / "stale.bin").write_text("stale")
    metadata = stage / ".cache" / "huggingface" / "download"
    metadata.mkdir(parents=True)
    (metadata / "stale.bin.metadata").write_text("stale")
    selected_metadata = metadata / "weights" / "model.bin.metadata"
    selected_metadata.parent.mkdir()
    selected_metadata.write_text("selected")

    reconcile_model_files(stage, {Path("weights/model.bin")})

    assert (stage / "weights" / "model.bin").read_text() == "selected"
    assert selected_metadata.read_text() == "selected"
    assert not (stage / "stale.bin").exists()
    assert not (metadata / "stale.bin.metadata").exists()


def test_download_pins_revision_reconciles_selection_and_promotes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    live = tmp_path / "models" / "org--model"
    live.mkdir(parents=True)
    (live / "stale.bin").write_text("old")
    invocations = []

    def download(*, repo_id, revision, local_dir, filename, cache_dir, tqdm_class):
        invocations.append((revision, Path(cache_dir), tqdm_class))
        target = Path(local_dir) / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("new")
        metadata = Path(local_dir) / ".cache" / "huggingface" / "download" / Path(filename).parent
        metadata.mkdir(parents=True, exist_ok=True)
        (metadata / f"{Path(filename).name}.metadata").write_text(f"{revision}\netag\n")
        return str(target)

    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    monkeypatch.setattr(model_module, "hf_hub_download", download)
    model = Model(repo_id="org/model", files=["weights/model.bin"])

    stats = model.download(progress=False)

    assert [invocation[0] for invocation in invocations] == [SHA]
    cache_dir = invocations[0][1]
    assert not cache_dir.exists()
    progress = invocations[0][2](total=1)
    assert progress.disable is True
    progress.close()
    assert model.commit == SHA
    assert stats == {"payload_files": 1, "payload_bytes": 3}
    assert (model.path / "weights" / "model.bin").read_text() == "new"
    assert not (model.path / "stale.bin").exists()


def test_failed_download_preserves_complete_live_model(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    live = tmp_path / "models" / "org--model"
    live.mkdir(parents=True)
    (live / "model.bin").write_text("old-complete")

    def fail_snapshot(repo_id, revision, local_dir, cache_dir, tqdm_class):
        assert revision == SHA
        assert Path(cache_dir) != Path(local_dir)
        (Path(local_dir) / "partial.bin").write_text("partial")
        raise RuntimeError("download failed")

    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    monkeypatch.setattr(model_module, "snapshot_download", fail_snapshot)
    model = Model(repo_id="org/model")

    with pytest.raises(RuntimeError, match="download failed"):
        model.download()

    assert (live / "model.bin").read_text() == "old-complete"
    assert not (live / "partial.bin").exists()
    assert model.commit is None
    assert not list(live.parent.glob(".org--model.stage-*"))
    assert not list(live.parent.glob(".org--model.hf-cache-*"))


def test_isolated_hf_cache_prevents_global_cache_copy_from_mutating_live_hardlink(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    live = tmp_path / "models" / "org--model"
    selected = live / "weights" / "model.bin"
    selected.parent.mkdir(parents=True)
    selected.write_text("old-complete")
    global_cache = tmp_path / "global-hf-cache"
    global_cache.mkdir()
    cached_blob = global_cache / "changed"
    cached_blob.write_text("corrupting-cache-hit")
    operation_caches: list[Path] = []

    def fail_safely(*, repo_id, revision, local_dir, filename, cache_dir, tqdm_class):
        target = Path(local_dir) / filename
        assert os.stat(target).st_ino == os.stat(selected).st_ino
        if cache_dir is None or Path(cache_dir) == global_cache:
            shutil.copyfile(cached_blob, target)
            raise RuntimeError("failed after risky in-place cache copy")
        operation_cache = Path(cache_dir)
        operation_caches.append(operation_cache)
        assert operation_cache != global_cache
        assert not operation_cache.is_relative_to(live)
        (operation_cache / "incomplete").write_text("partial")
        raise RuntimeError("isolated transfer failed")

    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    monkeypatch.setattr(model_module, "hf_hub_download", fail_safely)
    model = Model(repo_id="org/model", files=["weights/model.bin"])

    with pytest.raises(RuntimeError, match="isolated transfer failed"):
        model.download(progress=False)

    assert selected.read_text() == "old-complete"
    assert len(operation_caches) == 1
    assert not operation_caches[0].exists()


def test_unverified_staged_revision_does_not_replace_live_model(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    live = tmp_path / "models" / "org--model"
    selected = live / "weights" / "model.bin"
    selected.parent.mkdir(parents=True)
    selected.write_text("old")
    metadata = live / ".cache" / "huggingface" / "download" / "weights"
    metadata.mkdir(parents=True)
    (metadata / "model.bin.metadata").write_text(f"{'b' * 40}\netag\n")

    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    monkeypatch.setattr(model_module, "hf_hub_download", lambda **kwargs: str(selected))
    model = Model(repo_id="org/model", files=["weights/model.bin"])

    with pytest.raises(RuntimeError, match="not verified"):
        model.download()

    assert selected.read_text() == "old"
    assert model.commit is None


def test_selected_file_must_exist_at_pinned_revision(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    model = Model(repo_id="org/model", files=["missing.bin"])

    with pytest.raises(RuntimeError, match="not present"):
        model.download()


def test_retained_sibling_files_download_and_survive_reconcile(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    downloads: list[str] = []
    monkeypatch.setattr(model_module, "HfApi", make_fake_api(["README.md", "extra.bin", "weights/model.bin"]))
    monkeypatch.setattr(model_module, "hf_hub_download", fake_download_recording(downloads))
    model = Model(repo_id="org/model", files=["weights/model.bin"], retain_files=["README.md"])

    stats = model.download(progress=False)

    assert sorted(downloads) == ["README.md", "weights/model.bin"]
    assert stats == {"payload_files": 2, "payload_bytes": 6}
    assert (model.path / "weights" / "model.bin").read_text() == "new"
    assert (model.path / "README.md").read_text() == "new"
    assert not (model.path / "extra.bin").exists()


def test_stale_retained_files_are_dropped_with_warning(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    downloads: list[str] = []
    monkeypatch.setattr(model_module, "HfApi", make_fake_api(["README.md", "extra.bin", "weights/model.bin"]))
    monkeypatch.setattr(model_module, "hf_hub_download", fake_download_recording(downloads))
    model = Model(repo_id="org/model", files=["weights/model.bin"], retain_files=["gone.bin", "README.md"])

    with caplog.at_level(logging.WARNING, logger="modelcar-maker"):
        stats = model.download(progress=False)

    assert "gone.bin" in caplog.text
    assert sorted(downloads) == ["README.md", "weights/model.bin"]
    assert stats == {"payload_files": 2, "payload_bytes": 6}
    assert not (model.path / "gone.bin").exists()


def test_malformed_retained_path_does_not_fail_the_run(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    downloads: list[str] = []
    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    monkeypatch.setattr(model_module, "hf_hub_download", fake_download_recording(downloads))
    model = Model(repo_id="org/model", files=["weights/model.bin"], retain_files=["/etc/absolute.bin"])

    with caplog.at_level(logging.WARNING, logger="modelcar-maker"):
        stats = model.download(progress=False)

    assert "must be relative" in caplog.text
    assert downloads == ["weights/model.bin"]
    assert stats == {"payload_files": 1, "payload_bytes": 3}
    assert (model.path / "weights" / "model.bin").read_text() == "new"


def test_whole_repo_retain_downloads_full_listing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    snapshots: list[tuple[str, str]] = []

    def snapshot(repo_id, revision, local_dir, cache_dir, tqdm_class):
        snapshots.append((repo_id, revision))
        for name in ("README.md", "weights/model.bin"):
            target = Path(local_dir) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("fresh")
            metadata = Path(local_dir) / ".cache" / "huggingface" / "download" / Path(name).parent
            metadata.mkdir(parents=True, exist_ok=True)
            (metadata / f"{Path(name).name}.metadata").write_text(f"{revision}\netag\n")

    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    monkeypatch.setattr(model_module, "snapshot_download", snapshot)
    model = Model(repo_id="org/model", files=["weights/model.bin"], retain_whole_repo=True)

    stats = model.download(progress=False)

    assert snapshots == [("org/model", SHA)]
    assert stats == {"payload_files": 2, "payload_bytes": 10}
    assert (model.path / "README.md").read_text() == "fresh"
    assert (model.path / "weights" / "model.bin").read_text() == "fresh"


def test_invoked_entry_missing_file_still_fails_with_retention(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(model_module, "HfApi", FakeApi)
    model = Model(repo_id="org/model", files=["missing.bin"], retain_files=["README.md"])

    with pytest.raises(RuntimeError, match="not present"):
        model.download()


def test_seeded_overlap_file_is_not_refetched_at_stable_head(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    live = tmp_path / "models" / "org--model"
    overlap = live / "weights" / "model.bin"
    overlap.parent.mkdir(parents=True)
    overlap.write_text("kept-inode")
    metadata = live / ".cache" / "huggingface" / "download" / "weights"
    metadata.mkdir(parents=True)
    (metadata / "model.bin.metadata").write_text(f"{SHA}\netag\n")
    overlap_inode = os.stat(overlap).st_ino
    transferred: list[str] = []

    def download(*, repo_id, revision, local_dir, filename, cache_dir, tqdm_class):
        target = Path(local_dir) / filename
        staged_metadata = (
            Path(local_dir)
            / ".cache"
            / "huggingface"
            / "download"
            / Path(filename).parent
            / f"{Path(filename).name}.metadata"
        )
        if target.exists() and staged_metadata.exists() and staged_metadata.read_text().splitlines()[0] == revision:
            return str(target)
        transferred.append(filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("freshly-fetched")
        staged_metadata.parent.mkdir(parents=True, exist_ok=True)
        staged_metadata.write_text(f"{revision}\netag\n")
        return str(target)

    monkeypatch.setattr(model_module, "HfApi", make_fake_api(["README.md", "extra.bin", "weights/model.bin"]))
    monkeypatch.setattr(model_module, "hf_hub_download", download)
    model = Model(repo_id="org/model", files=["weights/model.bin"], retain_files=["README.md"])

    stats = model.download(progress=False)

    assert transferred == ["README.md"]
    assert os.stat(model.path / "weights" / "model.bin").st_ino == overlap_inode
    assert (model.path / "weights" / "model.bin").read_text() == "kept-inode"
    assert (model.path / "README.md").read_text() == "freshly-fetched"
    assert stats == {"payload_files": 2, "payload_bytes": 25}
