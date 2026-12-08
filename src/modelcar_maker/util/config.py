import os
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any

from dynaconf import Dynaconf

from .helpers import Truthy
from .helpers import normalize

skip_load = bool(Truthy(os.getenv("MODELCAR_MAKER_SKIP_LOAD_FILES", "false")))

default_config = Path(__file__).parent.joinpath("defaults.toml")
system_configs = [
    Path("/usr/share/modelcar-maker/config.toml"),
    Path("/etc/modelcar-maker/config.toml"),
]
user_config = Path(os.getenv("XDG_CONFIG_HOME", "~/.config")).expanduser().joinpath("modelcar-maker", "config.toml")
running_config = Path.cwd().joinpath("config.toml")
explicit_config = os.getenv("MODELCAR_MAKER_CONFIG")
include_configs = system_configs + [user_config, running_config]
if explicit_config is not None:
    if explicit_config.startswith("/"):
        explicit_config_path = Path(explicit_config)
    else:
        explicit_config_path = Path.cwd().joinpath(explicit_config)

    include_configs.append(explicit_config_path)

if skip_load:
    settings = Dynaconf(
        envvar_prefix="MODELCAR_MAKER",
        core_loaders=["TOML"],
        settings_files=[default_config],
        load_dotenv=False,
    )
else:
    settings = Dynaconf(
        envvar_prefix="MODELCAR_MAKER",
        core_loaders=["TOML"],
        settings_files=[default_config],
        load_dotenv=True,
        includes=include_configs,
        merge_enabled=True,
    )

MODEL_ENTRY_OPTIONS = ("files", "repo_id", "tag")
MODEL_CONTROL_KEYS = ("cleanup", "default")


@dataclass(frozen=True)
class ModelEntry:
    """A [models] config entry resolved for one lookup key.

    For keys backed by a config table, tag is fully resolved (an explicit per-entry tag, or one derived from
    the key) so the CLI can pass it to ModelcarImage explicitly. For keys without a config table, tag is None
    so ModelcarImage keeps deriving it from repo_id, which equals the key in that case.
    """

    key: str
    repo_id: str
    files: list[str] = field(default_factory=list)
    tag: str | None = None


def _reject_reserved_name(key: str) -> None:
    raise ValueError(
        f"Model entry '{key}' in the models config uses the reserved control key name '{key.lower()}'; "
        "model entries may not be named 'default' or 'cleanup'"
    )


def _validate_entry(key: str, entry: Mapping[str, Any]) -> None:
    unknown = sorted(option for option in entry.keys() if option.lower() not in MODEL_ENTRY_OPTIONS)
    if unknown:
        raise ValueError(
            f"Model entry '{key}' in the models config has unknown option(s) {', '.join(unknown)}; "
            f"supported options are: {', '.join(MODEL_ENTRY_OPTIONS)}"
        )
    for option in ("repo_id", "tag"):
        value = entry.get(option)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Model entry '{key}' option '{option}' must be a string, not {type(value).__name__}")
    files = entry.get("files")
    if files is not None:
        if not isinstance(files, list):
            raise ValueError(
                f"Model entry '{key}' option 'files' must be a list of strings, not {type(files).__name__}"
            )
        for item in files:
            if not isinstance(item, str):
                raise ValueError(
                    f"Model entry '{key}' option 'files' must contain only strings, not {type(item).__name__}"
                )


def validate_models_section(models: Mapping[str, Any]) -> None:
    """Validate every entry in the [models] section, raising ValueError on the first problem."""
    for key, value in models.items():
        if key.lower() in MODEL_CONTROL_KEYS:
            if isinstance(value, dict):
                _reject_reserved_name(key)
            continue
        if not isinstance(value, dict):
            raise ValueError(
                f"Model entry '{key}' in the models config must be a table of model options, not "
                f"{type(value).__name__}"
            )
        _validate_entry(key, value)


def resolve_model_entry(models: Mapping[str, Any], key: str) -> ModelEntry:
    """Resolve repo_id, files, and tag for one [models] lookup key (matched case-insensitively)."""
    if key.lower() in MODEL_CONTROL_KEYS:
        _reject_reserved_name(key)
    entry = models.get(key)
    if entry is None:
        return ModelEntry(key=key, repo_id=key)
    if not isinstance(entry, dict):
        raise ValueError(
            f"Model entry '{key}' in the models config must be a table of model options, not " f"{type(entry).__name__}"
        )
    _validate_entry(key, entry)
    tag = entry.get("tag")
    return ModelEntry(
        key=key,
        repo_id=entry.get("repo_id") or key,
        files=list(entry.get("files") or []),
        tag=tag if tag is not None else f"{normalize(key)}-modelcar",
    )


def resolve_model_entries(models: Mapping[str, Any], keys: Iterable[str]) -> dict[str, ModelEntry]:
    """Validate the whole [models] section, then resolve each requested lookup key."""
    validate_models_section(models)
    return {key: resolve_model_entry(models, key) for key in keys}
