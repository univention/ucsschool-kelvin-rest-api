# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import logging
import re
import subprocess
from pathlib import Path
from typing import IO

import pytest

from ucsschool.kelvin import host_ucr
from ucsschool.kelvin.host_ucr import (
    HOST_UCR_DIR,
    HOST_UCR_SOURCE_DIR,
    HostConfigRegistry,
    HostUcrError,
)
from univention.config_registry.backend import ConfigRegistry

BASE_FILES = (
    "base.conf",
    "base-defaults.conf",
    "base-forced.conf",
    "base-ldap.conf",
    "base-schedule.conf",
)


class ContainerConfigRegistry(ConfigRegistry):
    PREFIX: str = ""


def write_layer(directory: Path, name: str, values: dict[str, str]) -> None:
    lines = [f"# univention_ {name}", ""] + [f"{key}: {value}" for key, value in values.items()]
    (directory / name).write_text("\n".join(lines) + "\n")


def write_host_base(directory: Path, values: dict[str, str]) -> None:
    write_layer(directory, "base.conf", {"ldap/base": "dc=test", **values})


TRUNCATED_HOST_BASE_ERROR = (
    "Syncing the host UCR variables failed: Host UCR file /etc/univention/base.conf is unreadable"
    " or truncated: 'ldap/base' is not set. On the host, check that the file is complete, restore it"
    " from base.conf.bak if necessary, and restart the app."
)


@pytest.fixture(autouse=True)
def no_custom_baseconf(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UNIVENTION_BASECONF", raising=False)


@pytest.fixture(autouse=True)
def no_skip_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(host_ucr.SKIP_SYNC_ENV, raising=False)


@pytest.fixture(autouse=True)
def host_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "host"
    directory.mkdir()
    for name in BASE_FILES:
        write_layer(directory, name, {})
    write_host_base(directory, {})
    monkeypatch.setattr(HostConfigRegistry, "PREFIX", str(directory))
    return directory


@pytest.fixture(autouse=True)
def container_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "container"
    directory.mkdir()
    monkeypatch.setattr(ContainerConfigRegistry, "PREFIX", str(directory))
    return directory


def container_values() -> dict[str, str | None]:
    registry = ContainerConfigRegistry()
    registry.load()
    return dict(registry.items())


@pytest.mark.parametrize(
    "key,expected",
    [
        ("ucsschool/import/set/homedrive", True),
        ("ucsschool/ldap/default/groupprefix/pupils", True),
        ("ucsschool/validation/logging/enabled", True),
        ("groups/default/domainusers", True),
        ("users/default/administrator", True),
        ("dhcpd/ldap/base", True),
        ("ldap/server/name", True),
        ("ldap/server/port", True),
        ("mail/hosteddomains", True),
        ("ucsschool/singlemaster", True),
        ("ucsschool/local/oulist", True),
        ("ucsschool/username/max_length", True),
        ("ucsschool/default/share/nfs", True),
        ("ucsschool/kelvin/processes", False),
        ("ldap/hostdn", False),
        ("ldap/base", False),
        ("ldap/server/addition", False),
        ("server/role", False),
        ("hostname", False),
        ("domainname", False),
        ("proxy/filter/groupdefault/foo", False),
        ("ucsschool/singlemaster/foo", False),
        ("ucsschool/import", False),
    ],
)
def test_is_synced(key: str, expected: bool) -> None:
    assert host_ucr.is_synced(key) is expected


def test_synced_keys_expands_prefixes_of_all_registries() -> None:
    keys = host_ucr.synced_keys(
        {"ucsschool/import/a": "1", "ldap/hostdn": "x"},
        {"ucsschool/ldap/b": "2", "ucsschool/kelvin/c": "3"},
    )
    assert keys == sorted(host_ucr.SYNCED_KEYS | {"ucsschool/import/a", "ucsschool/ldap/b"})


def test_diff_sets_differing_and_unsets_missing_values() -> None:
    host = {"ucsschool/import/a": "new", "ucsschool/import/same": "1", "ldap/hostdn": "host"}
    container = {
        "ucsschool/import/a": "old",
        "ucsschool/import/same": "1",
        "ucsschool/import/gone": "x",
        "ldap/hostdn": "container",
        "server/role": "memberserver",
    }
    assert host_ucr.diff(host, container) == {"ucsschool/import/a": "new", "ucsschool/import/gone": None}


def test_diff_keeps_empty_string() -> None:
    assert host_ucr.diff({"ucsschool/singlemaster": ""}, {}) == {"ucsschool/singlemaster": ""}


def test_host_registry_reads_all_layers(host_dir: Path) -> None:
    write_layer(
        host_dir, "base-defaults.conf", {"ucsschool/import/a": "default", "ucsschool/import/b": "b"}
    )
    write_host_base(host_dir, {"ucsschool/import/a": "normal"})
    write_layer(host_dir, "base-forced.conf", {"ucsschool/singlemaster": "true"})
    registry = HostConfigRegistry()
    registry.load()
    assert registry["ucsschool/import/a"] == "normal"
    assert registry["ucsschool/import/b"] == "b"
    assert registry["ucsschool/singlemaster"] == "true"


@pytest.mark.parametrize("missing", ["base-ldap.conf", "base-schedule.conf"])
def test_host_registry_requires_all_files(host_dir: Path, missing: str) -> None:
    (host_dir / missing).unlink()
    (host_dir / "base-forced.conf").unlink()
    (host_dir / "base-forced.conf").mkdir()
    with pytest.raises(HostUcrError) as exc_info:
        HostConfigRegistry()
    assert str(exc_info.value) == (
        f"Host UCR files are missing or aren't regular files below {host_dir}:"
        f" {', '.join(sorted(('base-forced.conf', missing)))}. On the host, remove any directory"
        " of that name in /etc/univention, run 'ucr dump' to recreate the files, and recreate the"
        " container with 'univention-app reinitialize ucsschool-kelvin-rest-api'."
    )


def test_sync(host_dir: Path, container_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    write_host_base(host_dir, {"ucsschool/import/a": "new", "ldap/hostdn": "host"})
    write_layer(host_dir, "base-ldap.conf", {"ucsschool/singlemaster": "false"})
    write_layer(
        container_dir,
        "base.conf",
        {
            "ucsschool/import/a": "old",
            "ucsschool/import/gone": "x",
            "ldap/hostdn": "container",
            "ucsschool/kelvin/processes": "4",
        },
    )
    caplog.set_level(logging.INFO, logger=host_ucr.__name__)
    changes = host_ucr.sync(HostConfigRegistry(), ContainerConfigRegistry())
    assert changes == {
        "ucsschool/import/a": "new",
        "ucsschool/import/gone": None,
        "ucsschool/singlemaster": "false",
    }
    assert container_values() == {
        "ucsschool/import/a": "new",
        "ucsschool/singlemaster": "false",
        "ldap/hostdn": "container",
        "ucsschool/kelvin/processes": "4",
    }
    assert caplog.messages == [
        "ucsschool/import/a: 'old' -> 'new'",
        "ucsschool/import/gone: 'x' -> (unset)",
        "ucsschool/singlemaster: (unset) -> 'false'",
        "Synced 3 UCR variable(s) from the host.",
    ]


def test_sync_is_idempotent_with_shadowed_keys(
    host_dir: Path, container_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_host_base(host_dir, {"ucsschool/import/a": "1", "ucsschool/import/forced": "host"})
    write_layer(container_dir, "base-forced.conf", {"ucsschool/import/forced": "forced"})
    write_layer(container_dir, "base-defaults.conf", {"ucsschool/import/default": "default"})
    host = HostConfigRegistry()
    container = ContainerConfigRegistry()
    assert host_ucr.sync(host, container) == {
        "ucsschool/import/a": "1",
        "ucsschool/import/forced": "host",
    }
    base_conf = (container_dir / "base.conf").stat()
    caplog.clear()
    caplog.set_level(logging.INFO, logger=host_ucr.__name__)
    assert host_ucr.sync(host, container) == {}
    stat = (container_dir / "base.conf").stat()
    assert (stat.st_ino, stat.st_mtime_ns) == (base_conf.st_ino, base_conf.st_mtime_ns)
    assert "Synced 0 UCR variable(s) from the host." in caplog.messages
    assert [r.getMessage().split(":")[0] for r in caplog.records if r.levelno == logging.WARNING] == [
        "ucsschool/import/default",
        "ucsschool/import/forced",
    ]


@pytest.mark.parametrize(
    ("layer", "option"),
    [
        ("base-forced.conf", "--force"),
        ("base-ldap.conf", "--ldap-policy"),
        ("base-schedule.conf", "--schedule"),
    ],
)
def test_sync_warns_about_shadowing_container_layer(
    host_dir: Path,
    container_dir: Path,
    caplog: pytest.LogCaptureFixture,
    layer: str,
    option: str,
) -> None:
    write_host_base(host_dir, {"ucsschool/import/a": "host"})
    write_layer(container_dir, layer, {"ucsschool/import/a": "shadow"})
    host_ucr.sync(HostConfigRegistry(), ContainerConfigRegistry())
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
        "ucsschool/import/a: the host value 'host' doesn't take effect, because the container's"
        f" {layer} holds 'shadow'. To use the host value, run 'ucr unset {option}"
        " ucsschool/import/a' in the container and restart the app."
    ]


def test_sync_warns_about_container_default(
    host_dir: Path, container_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_layer(container_dir, "base-defaults.conf", {"ucsschool/import/a": "default"})
    host_ucr.sync(HostConfigRegistry(), ContainerConfigRegistry())
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
        "ucsschool/import/a: the host value (unset) doesn't take effect, because the container's"
        " base-defaults.conf holds 'default'."
    ]


@pytest.fixture
def patched_main(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_ucr, "ConfigRegistry", ContainerConfigRegistry)


@pytest.mark.usefixtures("patched_main")
def test_main_syncs(host_dir: Path, container_dir: Path) -> None:
    write_host_base(host_dir, {"ucsschool/import/a": "1"})
    assert host_ucr.main([]) == 0
    assert container_values() == {"ucsschool/import/a": "1"}


@pytest.mark.usefixtures("patched_main")
def test_main_lists_keys(
    host_dir: Path, container_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_host_base(host_dir, {"ucsschool/import/a": "1", "hostname": "h"})
    write_layer(container_dir, "base.conf", {"ucsschool/ldap/b": "2"})
    assert host_ucr.main(["--list"]) == 0
    assert capsys.readouterr().out.splitlines() == sorted(
        host_ucr.SYNCED_KEYS | {"ucsschool/import/a", "ucsschool/ldap/b"}
    )
    assert container_values() == {"ucsschool/ldap/b": "2"}


@pytest.mark.usefixtures("patched_main")
def test_main_list_fails_on_truncated_host_base(
    host_dir: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    (host_dir / "base.conf").write_text("ldap/base: dc=test\n")
    assert host_ucr.main(["--list"]) == 1
    assert capsys.readouterr().out == ""
    assert caplog.messages == [TRUNCATED_HOST_BASE_ERROR]


def assert_non_utf8_host_file_error(messages: list[str], name: str) -> None:
    assert len(messages) == 1
    assert messages[0].startswith(
        f"Syncing the host UCR variables failed: Host UCR file /etc/univention/{name} isn't valid"
        " UTF-8: 'utf-8' codec can't decode byte 0xff"
    )
    assert messages[0].endswith(
        ". On the host, replace the invalid bytes in that file and restart the app."
    )


@pytest.mark.usefixtures("patched_main")
def test_main_list_fails_on_non_utf8_host_file(host_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    (host_dir / "base.conf").write_bytes(
        b"# univention_ base.conf\n\nldap/base: dc=test\nfoo/bar: \xff\n"
    )
    assert host_ucr.main(["--list"]) == 1
    assert_non_utf8_host_file_error(caplog.messages, "base.conf")


@pytest.mark.usefixtures("patched_main")
def test_main_fails_on_missing_host_file(host_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    (host_dir / "base.conf").unlink()
    assert host_ucr.main([]) == 1
    assert caplog.messages == [
        "Syncing the host UCR variables failed: Host UCR files are missing or aren't regular files"
        f" below {host_dir}: base.conf. On the host, remove any directory of that name in"
        " /etc/univention, run 'ucr dump' to recreate the files, and recreate the container with"
        " 'univention-app reinitialize ucsschool-kelvin-rest-api'."
    ]


@pytest.mark.usefixtures("patched_main")
def test_main_fails_on_truncated_host_base(
    host_dir: Path, container_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_layer(container_dir, "base.conf", {"ucsschool/import/a": "1"})
    (host_dir / "base.conf").write_text("ldap/base: dc=test\n")
    assert host_ucr.main([]) == 1
    assert container_values() == {"ucsschool/import/a": "1"}
    assert caplog.messages == [TRUNCATED_HOST_BASE_ERROR]


@pytest.mark.usefixtures("patched_main")
def test_main_fails_on_unreadable_host_base(
    host_dir: Path,
    container_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    write_layer(container_dir, "base.conf", {"ucsschool/import/a": "1"})
    unreadable = str(host_dir / "base.conf")

    def deny(file: str, mode: str = "r", encoding: str | None = None) -> IO[str]:
        if file == unreadable:
            raise PermissionError(file)
        return open(file, mode, encoding=encoding)

    monkeypatch.setattr("univention.config_registry.backend.open", deny, raising=False)
    assert host_ucr.main([]) == 1
    assert container_values() == {"ucsschool/import/a": "1"}
    assert caplog.messages == [TRUNCATED_HOST_BASE_ERROR]


@pytest.mark.usefixtures("patched_main")
@pytest.mark.parametrize("name", BASE_FILES)
def test_main_fails_on_non_utf8_host_file(
    host_dir: Path, container_dir: Path, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    write_layer(container_dir, "base.conf", {"ucsschool/import/a": "1"})
    (host_dir / name).write_bytes(b"# univention_ base\n\nfoo/bar: \xff\n")
    assert host_ucr.main([]) == 1
    assert container_values() == {"ucsschool/import/a": "1"}
    assert_non_utf8_host_file_error(caplog.messages, name)


@pytest.mark.usefixtures("patched_main")
@pytest.mark.parametrize("argv", [[], ["--list"]])
def test_main_fails_on_non_utf8_container_file(
    container_dir: Path, caplog: pytest.LogCaptureFixture, argv: list[str]
) -> None:
    content = b"# univention_ base.conf\n\nucsschool/import/a: \xff\n"
    (container_dir / "base.conf").write_bytes(content)
    assert host_ucr.main(argv) == 1
    assert (container_dir / "base.conf").read_bytes() == content
    assert len(caplog.messages) == 1
    assert caplog.messages[0].startswith(
        f"Syncing the host UCR variables failed: Container UCR file {container_dir / 'base.conf'}"
        " isn't valid UTF-8: "
    )


@pytest.mark.usefixtures("patched_main")
def test_main_fails_on_unlockable_container_registry(
    container_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lock = container_dir / "base.conf.lock"
    lock.mkdir()
    assert host_ucr.main([]) == 1
    assert caplog.messages == [
        f"Syncing the host UCR variables failed: [Errno 21] Is a directory: '{lock}'"
    ]


@pytest.mark.usefixtures("patched_main")
@pytest.mark.parametrize("value", ["true", "True", "yes", "1", "on", "ture", "", "  "])
def test_main_skips_sync_unless_env_says_false(
    host_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    value: str,
) -> None:
    monkeypatch.setenv("SKIP_UCSSCHOOL_KELVIN_HOST_UCR_SYNC", value)
    write_host_base(host_dir, {"ucsschool/import/a": "1"})
    assert host_ucr.main([]) == 0
    assert container_values() == {}
    assert caplog.messages == [
        "Skipped syncing the host UCR variables, because SKIP_UCSSCHOOL_KELVIN_HOST_UCR_SYNC"
        f" is {value!r}."
    ]


@pytest.mark.usefixtures("patched_main")
@pytest.mark.parametrize("value", ["false", "FALSE", "no", "0", " Off "])
def test_main_syncs_when_env_says_false(
    host_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    monkeypatch.setenv("SKIP_UCSSCHOOL_KELVIN_HOST_UCR_SYNC", value)
    write_host_base(host_dir, {"ucsschool/import/a": "1"})
    assert host_ucr.main([]) == 0
    assert container_values() == {"ucsschool/import/a": "1"}
    assert not any(message.startswith("Skipped") for message in caplog.messages)


@pytest.mark.usefixtures("patched_main")
def test_main_syncs_when_env_is_unset(host_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    write_host_base(host_dir, {"ucsschool/import/a": "1"})
    assert host_ucr.main([]) == 0
    assert container_values() == {"ucsschool/import/a": "1"}
    assert not any(message.startswith("Skipped") for message in caplog.messages)


def repo_file(relative: str) -> Path:
    path = Path(__file__).parents[2] / relative
    if not path.exists():
        pytest.skip(f"{relative} isn't part of the Docker image")
    return path


def test_preinst_checks_the_synced_variables() -> None:
    preinst = repo_file("appcenter/preinst")
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && echo "$HOST_UCR_SYNCED_PREFIXES" && echo "$HOST_UCR_SYNCED_KEYS"',
            "bash",
            str(preinst),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    prefixes, keys = result.stdout.splitlines()
    assert tuple(prefixes.split()) == host_ucr.SYNCED_PREFIXES
    assert frozenset(keys.split()) == host_ucr.SYNCED_KEYS


@pytest.mark.parametrize(
    "compose,source_dir",
    [
        ("appcenter/compose.jinja", HOST_UCR_SOURCE_DIR),
        ("dev/docker-compose.yaml", "./_vm_config/host-ucr"),
    ],
)
def test_compose_mounts_the_host_ucr_files_read_only(compose: str, source_dir: str) -> None:
    text = repo_file(compose).read_text()
    mounts = re.findall(rf"^\s*- (\S+:{HOST_UCR_DIR}/\S*)$", text, re.MULTILINE)
    assert sorted(mounts) == sorted(
        f"{source_dir}/{name}:{HOST_UCR_DIR}/{name}:ro" for name in ConfigRegistry.BASES.values()
    )
