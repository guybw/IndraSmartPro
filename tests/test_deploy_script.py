"""Tests for scripts/deploy_to_ha.sh, run against a fake ssh and a fake `ha`.

The fake ssh runs the remote command locally with INDRA_CONFIG_DIR pointing at
a temporary directory standing in for /config, so nothing leaves the machine.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "deploy_to_ha.sh"
HOST = "root@homeassistant.invalid"
PORT = "2222"
INSTALLED_VERSION = "1.0.0"
COMMITTED_VERSION = "9.9.9"
BACKUP_NAME = re.compile(r"^indra-backup-1\.0\.0-\d{8}T\d{6}Z$")
SCRIPT_TIMEOUT_SECONDS = 30
USAGE_EXIT = 2

FAKE_SSH = """#!/bin/sh
# Records its arguments, then runs the remote command here, as ssh -p PORT HOST CMD would.
printf '%s\\n' "$*" >> "$FAKE_LOG_DIR/ssh.log"
[ "$1" = "-p" ] || exit 255
shift 3
exec sh -c "$*"
"""

FAKE_HA = """#!/bin/sh
# Records each `ha` call; `ha core check` fails when FAKE_HA_CHECK_FAILS is set.
printf '%s\\n' "$*" >> "$FAKE_LOG_DIR/ha.log"
if [ "$*" = "core check" ] && [ -n "${FAKE_HA_CHECK_FAILS:-}" ]; then
    echo "Configuration invalid" >&2
    exit 1
fi
"""


def _manifest(version: str) -> str:
    return f'{{\n  "domain": "indra",\n  "version": "{version}"\n}}\n'


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed checkout holding the script and an integration to deploy."""
    root = tmp_path / "repo"
    integration = root / "custom_components" / "indra"
    integration.mkdir(parents=True)
    (integration / "manifest.json").write_text(_manifest(COMMITTED_VERSION))
    (integration / "sensor.py").write_text("# new\n")
    (root / "scripts").mkdir()
    shutil.copy(SCRIPT, root / "scripts" / "deploy_to_ha.sh")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def config(tmp_path: Path) -> Path:
    """The /config of a Home Assistant with version 1.0.0 installed."""
    root = tmp_path / "config"
    installed = root / "custom_components" / "indra"
    installed.mkdir(parents=True)
    (installed / "manifest.json").write_text(_manifest(INSTALLED_VERSION))
    (installed / "sensor.py").write_text("# old\n")
    return root


@pytest.fixture
def fakes(tmp_path: Path) -> Path:
    """A directory holding the fake ssh and ha, and the logs they write."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("ssh", FAKE_SSH), ("ha", FAKE_HA)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)
    return bin_dir


def _run(repo, config, fakes, *args, check_fails=False):
    env = {
        **os.environ,
        "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}",
        "FAKE_LOG_DIR": str(fakes),
        "INDRA_CONFIG_DIR": str(config),
    }
    if check_fails:
        env["FAKE_HA_CHECK_FAILS"] = "1"
    return subprocess.run(
        ["sh", str(repo / "scripts" / "deploy_to_ha.sh"), *args],
        cwd=repo, env=env, capture_output=True, text=True,
        timeout=SCRIPT_TIMEOUT_SECONDS,
    )


def _log(fakes: Path, name: str) -> list[str]:
    path = fakes / f"{name}.log"
    return path.read_text().splitlines() if path.exists() else []


def _installed(config: Path) -> str:
    return (config / "custom_components" / "indra" / "sensor.py").read_text()


def _backups(config: Path) -> list[Path]:
    return sorted(config.glob("indra-backup-*"))


def test_deploy_installs_the_committed_integration_checks_and_restarts(
    repo, config, fakes
) -> None:
    result = _run(repo, config, fakes, HOST, PORT)

    assert (result.returncode, _installed(config), _log(fakes, "ha")) == (
        0, "# new\n", ["core check", "core restart"]
    )


def test_deploy_backs_up_the_installed_version_with_its_version_and_time(
    repo, config, fakes
) -> None:
    _run(repo, config, fakes, HOST, PORT)

    backups = _backups(config)
    assert [b.name for b in backups if BACKUP_NAME.match(b.name)] == [
        b.name for b in backups
    ] and (backups[0] / "sensor.py").read_text() == "# old\n"


def test_deploy_connects_to_the_given_host_and_port(repo, config, fakes) -> None:
    _run(repo, config, fakes, HOST, PORT)

    assert _log(fakes, "ssh")[0].startswith(f"-p {PORT} {HOST} ")


def test_deploy_leaves_no_staging_directory_behind(repo, config, fakes) -> None:
    _run(repo, config, fakes, HOST, PORT)

    assert sorted(p.name for p in config.iterdir() if not p.name.startswith("indra-backup-")) == [
        "custom_components"
    ]


def test_failed_core_check_restores_the_previous_version_without_restarting(
    repo, config, fakes
) -> None:
    result = _run(repo, config, fakes, HOST, PORT, check_fails=True)

    assert (result.returncode != 0, _installed(config), _log(fakes, "ha")) == (
        True, "# old\n", ["core check"]
    )


def test_upload_without_a_manifest_is_not_installed(repo, config, fakes) -> None:
    _git(repo, "rm", "-q", "custom_components/indra/manifest.json")
    _git(repo, "commit", "-q", "-m", "drop manifest")

    result = _run(repo, config, fakes, HOST, PORT)

    assert (result.returncode != 0, _installed(config), _log(fakes, "ha")) == (
        True, "# old\n", []
    )


def test_deploy_onto_a_fresh_install_needs_no_backup(repo, tmp_path, fakes) -> None:
    empty_config = tmp_path / "empty-config"
    empty_config.mkdir()

    result = _run(repo, empty_config, fakes, HOST, PORT)

    assert (result.returncode, _installed(empty_config), _backups(empty_config)) == (
        0, "# new\n", []
    )


def test_deploy_refuses_a_tree_with_uncommitted_changes(repo, config, fakes) -> None:
    (repo / "custom_components" / "indra" / "sensor.py").write_text("# edited\n")

    result = _run(repo, config, fakes, HOST, PORT)

    assert (result.returncode != 0, _log(fakes, "ssh"), _installed(config)) == (
        True, [], "# old\n"
    )


def test_deploy_ignores_untracked_files_it_would_never_upload(
    repo, config, fakes
) -> None:
    """git archive ships HEAD only, so an untracked file cannot reach the host."""
    (repo / "notes.txt").write_text("scratch\n")

    result = _run(repo, config, fakes, HOST, PORT)

    assert (result.returncode, _installed(config)) == (0, "# new\n")


def test_rollback_restores_the_newest_backup_and_restarts(repo, config, fakes) -> None:
    for stamp, content in (("20261201T090000Z", "# older\n"), ("20261205T090000Z", "# newer\n")):
        backup = config / f"indra-backup-{INSTALLED_VERSION}-{stamp}"
        backup.mkdir()
        (backup / "manifest.json").write_text(_manifest(INSTALLED_VERSION))
        (backup / "sensor.py").write_text(content)

    result = _run(repo, config, fakes, "--rollback", HOST, PORT)

    assert (result.returncode, _installed(config), _log(fakes, "ha")) == (
        0, "# newer\n", ["core restart"]
    )


def test_rollback_without_a_backup_changes_nothing(repo, config, fakes) -> None:
    result = _run(repo, config, fakes, "--rollback", HOST, PORT)

    assert (result.returncode != 0, _installed(config), _log(fakes, "ha")) == (
        True, "# old\n", []
    )


@pytest.mark.parametrize(
    "args", [(), (HOST,), (HOST, "not-a-port"), ("--rollback", HOST)],
    ids=["nothing", "no-port", "bad-port", "rollback-no-port"],
)
def test_host_and_numeric_port_are_required(repo, config, fakes, args) -> None:
    result = _run(repo, config, fakes, *args)

    assert (result.returncode, _log(fakes, "ssh")) == (USAGE_EXIT, [])
