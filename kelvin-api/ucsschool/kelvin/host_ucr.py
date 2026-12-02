# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import argparse
import logging
import os
from collections.abc import Iterable, Mapping, Sequence

from univention.config_registry.backend import ConfigRegistry, ReadOnlyConfigRegistry

HOST_UCR_DIR = "/host-ucr"
HOST_UCR_SOURCE_DIR = "/etc/univention"
SKIP_SYNC_ENV = "SKIP_UCSSCHOOL_KELVIN_HOST_UCR_SYNC"
SYNC_ENV_VALUES = frozenset({"false", "no", "0", "off"})

SYNCED_PREFIXES = (
    "groups/default/",
    "ucsschool/import/",
    "ucsschool/ldap/",
    "ucsschool/validation/",
    "users/default/",
)
SYNCED_KEYS = frozenset(
    {
        "dhcpd/ldap/base",
        "ldap/server/name",
        "ldap/server/port",
        "mail/hosteddomains",
        "ucsschool/default/share/nfs",
        "ucsschool/local/oulist",
        "ucsschool/singlemaster",
        "ucsschool/username/max_length",
    }
)

UNSET_OPTIONS = {
    ConfigRegistry.LDAP: "--ldap-policy",
    ConfigRegistry.SCHEDULE: "--schedule",
    ConfigRegistry.FORCED: "--force",
}

logger = logging.getLogger(__name__)


class HostUcrError(Exception):
    pass


class HostConfigRegistry(ReadOnlyConfigRegistry):
    PREFIX: str = HOST_UCR_DIR

    def __init__(self) -> None:
        missing = [
            name
            for name in sorted(self.BASES.values())
            if not os.path.isfile(os.path.join(self.PREFIX, name))
        ]
        if missing:
            raise HostUcrError(
                f"Host UCR files are missing or aren't regular files below {self.PREFIX}:"
                f" {', '.join(missing)}. On the host, remove any directory of that name in"
                f" {HOST_UCR_SOURCE_DIR}, run 'ucr dump' to recreate the files, and recreate the"
                " container with 'univention-app reinitialize ucsschool-kelvin-rest-api'."
            )
        super().__init__()


def is_synced(key: str) -> bool:
    return key in SYNCED_KEYS or key.startswith(SYNCED_PREFIXES)


def synced_keys(*registries: Iterable[str]) -> list[str]:
    keys = set(SYNCED_KEYS)
    for registry in registries:
        keys.update(key for key in registry if is_synced(key))
    return sorted(keys)


def diff(host: Mapping[str, str], container: Mapping[str, str]) -> dict[str, str | None]:
    return {
        key: host.get(key) for key in synced_keys(host, container) if host.get(key) != container.get(key)
    }


def load(registry: ReadOnlyConfigRegistry, side: str, directory: str, fix: str = "") -> None:
    """Load the layers one by one, so that a decode error names its file in `directory`."""
    for layer in registry._registry.values():
        try:
            layer.load()
        except UnicodeDecodeError as exc:
            path = os.path.join(directory, os.path.basename(layer.file))
            raise HostUcrError(f"{side} UCR file {path} isn't valid UTF-8: {exc}.{fix}") from exc
    registry.load()


def load_host(host: ReadOnlyConfigRegistry) -> None:
    load(
        host,
        "Host",
        HOST_UCR_SOURCE_DIR,
        " On the host, replace the invalid bytes in that file and restart the app.",
    )
    if not host.get("ldap/base"):
        raise HostUcrError(
            f"Host UCR file {HOST_UCR_SOURCE_DIR}/base.conf is unreadable or truncated:"
            " 'ldap/base' is not set. On the host, check that the file is complete, restore it"
            " from base.conf.bak if necessary, and restart the app."
        )


def format_value(value: str | None) -> str:
    return "(unset)" if value is None else repr(value)


def warn_shadowed(key: str, host_value: str | None, scope: int, value: str) -> None:
    layer = ConfigRegistry.BASES.get(scope, "$UNIVENTION_BASECONF")
    message = "%s: the host value %s doesn't take effect, because the container's %s holds %r."
    args = [key, format_value(host_value), layer, value]
    if scope in UNSET_OPTIONS:
        message += " To use the host value, run 'ucr unset %s %s' in the container and restart the app."
        args += [UNSET_OPTIONS[scope], key]
    logger.warning(message, *args)


def sync(host: ReadOnlyConfigRegistry, container: ConfigRegistry) -> dict[str, str | None]:
    load_host(host)
    container.lock()
    try:
        load(container, "Container", container.PREFIX)
        changes = diff(host, container._layer)
        updates = container.update(changes)
        if updates:
            container.save()
    finally:
        container.unlock()
    for key, (old_value, new_value) in updates.items():
        logger.info("%s: %s -> %s", key, format_value(old_value), format_value(new_value))
    logger.info("Synced %d UCR variable(s) from the host.", len(changes))
    effective = dict(container.items(getscope=True))
    for key, host_value in diff(host, container).items():
        warn_shadowed(key, host_value, *effective[key])
    return changes


def skip_reason() -> str | None:
    value = os.environ.get(SKIP_SYNC_ENV)
    if value is not None and value.strip().lower() not in SYNC_ENV_VALUES:
        return f"{SKIP_SYNC_ENV} is {value!r}"
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync the Kelvin-relevant UCR variables of the Docker host into the container.",
        epilog=(
            f"The sync is skipped if {SKIP_SYNC_ENV} is set to anything but false, no, 0 or off"
            " (ignoring case), an empty value included."
        ),
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_keys",
        help="print the synced UCR variable names and exit",
    )
    list_keys = parser.parse_args(argv).list_keys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not list_keys and (reason := skip_reason()):
        logger.warning("Skipped syncing the host UCR variables, because %s.", reason)
        return 0
    try:
        host = HostConfigRegistry()
        container = ConfigRegistry()
        if list_keys:
            load_host(host)
            load(container, "Container", container.PREFIX)
            print("\n".join(synced_keys(host, container)))
        else:
            sync(host, container)
    except (HostUcrError, OSError) as exc:
        logger.error("Syncing the host UCR variables failed: %s", exc)
        return 1
    return 0
