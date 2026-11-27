"""Load and validate the application configuration."""

import copy
import ipaddress
import logging
import os
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from sluice.defaults import DEFAULT_CONFIG


_ROOT_FIELDS = {"providers"}
_PROVIDER_FIELDS = {"name", "base_url", "key_env", "models"}
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_LOGGER = logging.getLogger(__name__)


class ConfigError(ValueError):
    """Raised when config.toml is unavailable or invalid."""


def load_config(path: Path | None = None) -> dict:
    """Load and validate config.toml, or built-in defaults when it is absent."""
    config_path = path if path is not None else Path.cwd() / "config.toml"

    try:
        with config_path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except FileNotFoundError:
        if path is None and not os.path.lexists(config_path):
            config = copy.deepcopy(DEFAULT_CONFIG)
            _validate_config(config)
            _LOGGER.info(
                "config.toml is absent; loaded built-in defaults. "
                "See config.example.toml to customize providers."
            )
            return config
        if path is not None and not os.path.lexists(config_path):
            raise ConfigError(
                "config.toml is missing; copy config.example.toml to config.toml "
                "and edit it."
            ) from None
        raise ConfigError(
            "Could not read config.toml; check that it exists and is accessible."
        ) from None
    except tomllib.TOMLDecodeError:
        raise ConfigError(
            "config.toml is not valid TOML; correct its syntax and try again."
        ) from None
    except (OSError, UnicodeDecodeError):
        raise ConfigError(
            "Could not read config.toml; check its permissions and UTF-8 encoding."
        ) from None

    _validate_config(config)
    return config


def _validate_config(config: object) -> None:
    if not isinstance(config, dict):
        raise ConfigError("config.toml must contain a providers list.")

    _check_fields(config, _ROOT_FIELDS, "top-level config")
    providers = config.get("providers")
    if not isinstance(providers, list) or not providers:
        raise ConfigError("config.toml must contain a non-empty providers list.")

    provider_names: set[str] = set()
    for index, provider in enumerate(providers, start=1):
        if not isinstance(provider, dict):
            raise ConfigError(f"Provider {index} must be a table.")
        _check_fields(provider, _PROVIDER_FIELDS, f"provider {index}")

        for field in ("name", "base_url", "key_env", "models"):
            if field not in provider:
                raise ConfigError(f"Provider {index} is missing required field {field}.")

        name = provider["name"]
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"Provider {index} name must be a non-empty string.")
        if name in provider_names:
            raise ConfigError("Provider names must be unique.")
        provider_names.add(name)

        base_url = provider["base_url"]
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigError(f"Provider {index} base_url must be a non-empty URL.")
        _validate_base_url(base_url, index)

        key_env = provider["key_env"]
        key_names = [key_env] if isinstance(key_env, str) else key_env
        if not isinstance(key_env, (str, list)) or not key_names:
            raise ConfigError(
                f"Provider {index} key_env must be a valid environment variable "
                "name or a non-empty list of names."
            )
        if any(
            not isinstance(key_name, str) or not _ENV_NAME.fullmatch(key_name)
            for key_name in key_names
        ):
            raise ConfigError(
                f"Provider {index} key_env must contain valid environment variable names."
            )
        if len(set(key_names)) != len(key_names):
            raise ConfigError(
                f"Provider {index} key_env must not contain duplicate names."
            )

        models = provider["models"]
        if not isinstance(models, list) or not models:
            raise ConfigError(f"Provider {index} models must be a non-empty list.")
        model_ids: set[str] = set()
        for model_id in models:
            if not isinstance(model_id, str) or not model_id.strip():
                raise ConfigError(
                    f"Provider {index} model IDs must be non-empty strings."
                )
            if model_id in model_ids:
                raise ConfigError(
                    f"Provider {index} must not contain duplicate model IDs."
                )
            model_ids.add(model_id)


def _check_fields(table: dict, allowed: set[str], description: str) -> None:
    if table.keys() - allowed:
        raise ConfigError(f"Unsupported field in {description}.")


def _validate_base_url(base_url: str, provider_index: int) -> None:
    try:
        parsed = urlsplit(base_url)
        hostname = parsed.hostname
        # Accessing port also rejects malformed port values.
        parsed.port
    except ValueError:
        raise ConfigError(f"Provider {provider_index} base_url is not a valid URL.") from None

    if (
        any(character.isspace() for character in base_url)
        or parsed.scheme not in {"https", "http"}
        or not parsed.netloc
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or "?" in base_url
        or "#" in base_url
    ):
        raise ConfigError(
            f"Provider {provider_index} base_url must be HTTPS, or local HTTP, "
            "without credentials, query, or fragment."
        )

    if parsed.scheme == "http" and not _is_loopback_host(hostname):
        raise ConfigError(
            f"Provider {provider_index} may use HTTP only for localhost or a loopback IP."
        )


def _is_loopback_host(hostname: str) -> bool:
    if hostname.rstrip(".").lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False
