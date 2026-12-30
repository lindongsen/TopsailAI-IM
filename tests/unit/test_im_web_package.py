'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Unit tests for the im_web channel's own deb package.

The im_web channel ships as a separate package with its own unit, its own config
template and its own lifecycle, so the properties worth pinning are the ones
that decide whether an install ends with a running service and whether the
listener package stays untouched:

1. The package declares the listener as a dependency, installs under its own
   root, and declares its config template as a conffile.
2. The unit loads the environment the same way the listener unit does: bash
   sources the gateway weixin.env first and the im_web template second, so the
   listen address and the port come from the file and are never hardcoded.
3. postinst enables and starts the unit, and runs as the listener's account,
   because the bridge socket is mode 0600 and owned by that account.
4. prerm stops and removes the unit on remove and purge, and leaves it alone on
   upgrade.
5. The listener package no longer ships `endpoints/im_web/`: the channel has one owner.

The environment-loading tests run the real bash line from the unit, so the
`${VAR:-default}` semantics are exercised rather than asserted as text.
'''

import os
import re
import shutil
import subprocess

import pytest

import im_web_config

PROJECT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
MAKEFILE_PATH = os.path.join(PROJECT_DIR, "Makefile")
CONTROL_PATH = os.path.join(PROJECT_DIR, "deploy", "deb-im-web", "control")
CONFFILES_PATH = os.path.join(PROJECT_DIR, "deploy", "deb-im-web", "conffiles")
POSTINST_PATH = os.path.join(PROJECT_DIR, "deploy", "deb-im-web", "postinst")
PRERM_PATH = os.path.join(PROJECT_DIR, "deploy", "deb-im-web", "prerm")
UNIT_PATH = os.path.join(PROJECT_DIR, "deploy", "topsailai-weixin-im-web.service")
WEB_ENV_PATH = os.path.join(PROJECT_DIR, "config", "im-web.env")
LISTENER_ENV_PATH = os.path.join(PROJECT_DIR, "config", "weixin.env")

IM_WEB_PACKAGE = "topsailai-weixin-im-web"
IM_WEB_INSTALL_DIR = "/opt/topsailai-weixin-im-web"
UNIT_NAME = "topsailai-weixin-im-web.service"


def _read(path: str) -> str:
    """Return one file's content as text.

    Args:
        path (str): Absolute path of the file.

    Returns:
        str: The file content.
    """
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _directives(text: str) -> str:
    """Return the non-comment lines of a unit or script.

    A comment that explains why a value is absent must not read as the value
    itself, so the assertions look at the effective lines only.

    Args:
        text (str): The file content.

    Returns:
        str: The content with comment lines removed.
    """
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def _exec_start(unit: str) -> str:
    """Return the ExecStart command line of the unit template.

    Args:
        unit (str): The unit template content.

    Returns:
        str: The command after `ExecStart=`.
    """
    line = next(
        line for line in unit.splitlines() if line.startswith("ExecStart=")
    )
    return line[len("ExecStart="):]


def _render_exec_start(tmp_path, gateway_env: str, im_web_env: str) -> str:
    """Render the unit's ExecStart against temporary directories.

    The command is rewritten so it prints the environment instead of starting
    the server, which is what proves the sourcing order and the defaults.

    Args:
        tmp_path: The pytest temporary directory.
        gateway_env (str): Content of the gateway weixin.env, or "" for none.
        im_web_env (str): Content of the im_web template.

    Returns:
        str: The rendered command line.
    """
    im_web_dir = tmp_path / "im-web-install"
    listener_dir = tmp_path / "listener-install"
    gateway_dir = tmp_path / "gateway"
    (im_web_dir / "config").mkdir(parents=True)
    listener_dir.mkdir()
    gateway_dir.mkdir()
    (im_web_dir / "config" / "im-web.env").write_text(im_web_env, encoding="utf-8")
    if gateway_env:
        (gateway_dir / "weixin.env").write_text(gateway_env, encoding="utf-8")

    command = _exec_start(_read(UNIT_PATH))
    command = command.replace("__IM_WEB_DIR__", str(im_web_dir))
    command = command.replace("__LISTENER_DIR__", str(listener_dir))
    command = command.replace("__GATEWAY_DIR__", str(gateway_dir))
    command = command.replace(
        "exec /usr/bin/python3 endpoints/im_web/im_web_server.py", "env"
    )
    return command


def _run_env(tmp_path, gateway_env: str, im_web_env: str, extra_env=None) -> dict:
    """Run the unit's environment line and return the resulting environment.

    Args:
        tmp_path: The pytest temporary directory.
        gateway_env (str): Content of the gateway weixin.env, or "" for none.
        im_web_env (str): Content of the im_web template.
        extra_env (dict | None): Variables exported before the command runs.

    Returns:
        dict: The environment the server would have received.
    """
    command = _render_exec_start(tmp_path, gateway_env, im_web_env)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    env.update(extra_env or {})
    result = subprocess.run(
        ["/bin/bash", "-c", command],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    parsed = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            name, value = line.split("=", 1)
            parsed[name] = value
    return parsed


def test_package_control_declares_the_listener_dependency():
    """The im_web package depends on the listener, because the socket is its own."""
    control = _read(CONTROL_PATH)

    assert f"Package: {IM_WEB_PACKAGE}" in control
    depends = next(
        line for line in control.splitlines() if line.startswith("Depends:")
    )
    for name in ("topsailai-weixin", "python3", "systemd", "bash"):
        assert name in depends, f"{name} missing from Depends: {depends}"
    assert "Version: __VERSION__" in control
    assert "Architecture: __ARCH__" in control
    assert "__INSTALL_DIR__" in control


def test_package_control_does_not_pin_a_python_version():
    """The channel is stdlib-only, so any system python3 must satisfy it.

    A version pin makes the package uninstallable on a host whose `python3`
    package is older, which is exactly what happened on Ubuntu 20.04 focal
    (python3 3.8.2). The unit runs `/usr/bin/python3`, so the pin and the unit
    disagreed with each other.
    """
    control = _read(CONTROL_PATH)

    depends = next(
        line for line in control.splitlines() if line.startswith("Depends:")
    )
    assert "python3" in depends
    assert "python3 (" not in depends, f"python3 must carry no version pin: {depends}"


def _python38() -> str:
    """Return a Python 3.8 interpreter path, or "" when none is available.

    The im_web channel must import on the oldest interpreter a supported host can
    offer, so the test looks for a real 3.8 rather than asserting the source
    text. `uv python find` is tried second because a developer machine may keep
    the interpreter in uv's store instead of on PATH.

    Returns:
        str: Absolute path of a 3.8 interpreter, or "" when none exists.
    """
    found = shutil.which("python3.8")
    if found:
        return found
    uv = shutil.which("uv")
    if uv is None:
        return ""
    result = subprocess.run(
        [uv, "python", "find", "3.8"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    path = result.stdout.strip()
    return path if result.returncode == 0 and os.path.exists(path) else ""


def test_im_web_modules_import_under_python_38():
    """Every shipped channel module must import on Python 3.8.

    The package declares no python3 version pin, so a focal host runs the
    channel on 3.8. An annotation such as `tuple[str, ...]` or `X | None` is
    evaluated at import there unless the module postpones it, and the failure
    appears only after the package is installed.
    """
    interpreter = _python38()
    if not interpreter:
        pytest.skip("no Python 3.8 interpreter is available")

    script = (
        "import sys; "
        "sys.path.insert(0, sys.argv[1]); "
        "sys.path.insert(0, sys.argv[2]); "
        "import im_web_config, im_web_bridge, im_web_ledger, im_web_media, im_web_page, "
        "im_web_page_parser, im_web_page_script, im_web_page_style, im_web_server; "
        "print(sys.version.split()[0])"
    )
    result = subprocess.run(
        [
            interpreter,
            "-S",
            "-c",
            script,
            os.path.join(PROJECT_DIR, "endpoints", "im_web"),
            os.path.join(PROJECT_DIR, "plugin_weixin"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().startswith("3.8"), result.stdout


def test_package_conffiles_declares_the_im_web_template():
    """The operator's im_web settings must survive an upgrade."""
    conffiles = _read(CONFFILES_PATH)

    assert conffiles.strip() == "__INSTALL_DIR__/config/im-web.env"


def test_unit_runs_the_system_interpreter_without_uv():
    """The channel is stdlib-only, so the unit needs no virtualenv."""
    unit = _directives(_read(UNIT_PATH))

    assert "exec /usr/bin/python3 endpoints/im_web/im_web_server.py" in unit
    assert "uv " not in unit
    assert "WorkingDirectory=__IM_WEB_DIR__" in unit
    assert "User=__USER__" in unit
    assert "Environment=HOME=__HOME__" in unit
    assert "Restart=always" in unit
    assert "WantedBy=multi-user.target" in unit
    assert "SyslogIdentifier=topsailai-weixin-im-web" in unit
    assert "PrivateTmp=no" in unit
    assert "NoNewPrivileges=yes" in unit
    assert "After=network-online.target topsailai-weixin.service" in unit


def test_unit_publishes_the_ledger_cli_directory_on_its_path():
    """The ledger sidebar runs a CLI the service PATH would not otherwise hold.

    systemd gives a service a minimal PATH and never reads /etc/profile.d, so
    without this line the sidebar reports the CLI as missing on a host where it
    is installed and working.
    """
    unit = _directives(_read(UNIT_PATH))

    assert "Environment=PATH=__TOPSAILAI_BIN_DIR__:/usr/local/bin:/usr/bin:/bin" in unit


def test_postinst_resolves_the_ledger_cli_directory():
    """The unit's PATH entry is resolved at install time, never hardcoded."""
    postinst = _read(POSTINST_PATH)

    assert 'command -v topsailai-data' in postinst
    assert 'dirname "$(readlink -f "$(command -v topsailai-data)")"' in postinst
    assert "dpkg-query -L topsailai-data" in postinst
    assert '-e "s|__TOPSAILAI_BIN_DIR__|${TOPSAILAI_DATA_BIN_DIR}|g"' in postinst


def _run_cli_directory_resolution(tmp_path, path_dirs, dpkg_listing):
    """Run postinst's CLI-directory block with a controlled PATH and dpkg-query.

    The block is cut out of the real postinst, so the test exercises the shipped
    code rather than a copy of it. A fake dpkg-query prints the given listing.

    Args:
        tmp_path: The pytest temporary directory.
        path_dirs (list[str]): Directories placed on PATH, in order.
        dpkg_listing (str): Lines the fake dpkg-query prints, or empty for none.

    Returns:
        tuple: The resolved directory and the block's log output.
    """
    postinst = _read(POSTINST_PATH)
    start = postinst.index("# --- topsailai-data CLI directory")
    end = postinst.index("# --- Legacy configuration migration")
    block = postinst[start:end]

    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    listing = tmp_path / "dpkg-listing.txt"
    listing.write_text(dpkg_listing, encoding="utf-8")
    dpkg_query = bin_dir / "dpkg-query"
    dpkg_query.write_text(
        "#!/bin/sh\n"
        f"cat {listing}\n",
        encoding="utf-8",
    )
    dpkg_query.chmod(0o755)

    script = (
        "set -euo pipefail\n"
        'function log() { echo "[topsailai-weixin-im-web] $*"; }\n'
        + block
        + '\nprintf "RESULT=%s\\n" "${TOPSAILAI_DATA_BIN_DIR}"\n'
    )
    result = subprocess.run(
        ["/bin/bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": ":".join([str(bin_dir), *path_dirs, "/usr/bin", "/bin"])},
    )
    assert result.returncode == 0, result.stderr
    resolved = next(
        line.split("=", 1)[1]
        for line in result.stdout.splitlines()
        if line.startswith("RESULT=")
    )
    return resolved, result.stdout


def test_cli_directory_ignores_a_core_cli_that_does_not_hold_the_data_cli(tmp_path):
    """A `topsailai` checkout on PATH must not name the data CLI's directory.

    The two CLIs are separate packages with separate prefixes, so the directory
    of `topsailai` can hold no `topsailai-data` at all; publishing it leaves the
    sidebar reporting the CLI as missing.
    """
    core_dir = tmp_path / "core"
    core_dir.mkdir()
    core = core_dir / "topsailai"
    core.write_text("#!/bin/sh\n", encoding="utf-8")
    core.chmod(0o755)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    data = data_dir / "topsailai-data"
    data.write_text("#!/bin/sh\n", encoding="utf-8")
    data.chmod(0o755)

    resolved, output = _run_cli_directory_resolution(
        tmp_path,
        [str(core_dir)],
        f"{data_dir}/topsailai-data\n{data_dir}/README.md\n",
    )

    assert resolved == str(data_dir)
    assert f"ledger CLI directory: {data_dir}" in output


def test_cli_directory_is_empty_when_no_cli_is_installed(tmp_path):
    """A host without the CLI still installs; the entry stays empty."""
    resolved, output = _run_cli_directory_resolution(tmp_path, [], "")

    assert resolved == ""
    assert "WARN" in output


def test_unit_sources_the_gateway_env_before_the_im_web_template():
    """The gateway file wins over the im_web template's defaults."""
    command = _exec_start(_read(UNIT_PATH))

    assert "set -a" in command
    assert "set +a" in command
    gateway_index = command.index("__GATEWAY_DIR__/weixin.env")
    im_web_index = command.index("__IM_WEB_DIR__/config/im-web.env")
    assert gateway_index < im_web_index, "the gateway env must be sourced first"
    assert "if [ -f __GATEWAY_DIR__/weixin.env ]" in command


def test_unit_hardcodes_neither_the_host_nor_the_port():
    """Both values come from the env file, so the unit names neither."""
    unit = _directives(_read(UNIT_PATH))

    assert "TOPSAILAI_WEIXIN_IM_WEB_HOST" not in unit
    assert "TOPSAILAI_WEIXIN_IM_WEB_PORT" not in unit
    assert "8787" not in unit
    assert "127.0.0.1" not in unit


def test_im_web_env_template_declares_the_channel_keys_with_code_defaults():
    """Every im_web key is declared with the default the code itself uses."""
    template = _read(WEB_ENV_PATH)

    expected = {
        "TOPSAILAI_WEIXIN_IM_WEB_HOST": im_web_config.DEFAULT_HOST,
        "TOPSAILAI_WEIXIN_IM_WEB_PORT": str(im_web_config.DEFAULT_PORT),
        "TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES": str(im_web_config.DEFAULT_MAX_MESSAGES),
        "TOPSAILAI_WEIXIN_IM_WEB_ALLOWED_HOSTS": ",".join(
            im_web_config.DEFAULT_ALLOWED_HOSTS
        ),
    }
    for name, default in expected.items():
        line = f'{name}="${{{name}:-{default}}}"'
        assert line in template, f"missing declaration: {line}"

    # The upload directory has no constant default: the code derives it from the
    # listener's media directory, so the template declares it empty.
    upload = "TOPSAILAI_WEIXIN_IM_WEB_UPLOAD_DIR"
    assert f'{upload}="${{{upload}:-}}"' in template, "missing upload dir declaration"

    # The metadata switch is a boolean: the code default is False, so the
    # template declares the shell spelling of off.
    show_meta = im_web_config.ENV_SHOW_META
    assert f'{show_meta}="${{{show_meta}:-0}}"' in template, (
        "missing show-meta declaration"
    )
    assert im_web_config.DEFAULT_SHOW_META is False

    # The time format is a mode: the code default is local, so the template
    # declares that spelling.
    time_format = im_web_config.ENV_TIME_FORMAT
    assert f'{time_format}="${{{time_format}:-{im_web_config.DEFAULT_TIME_FORMAT}}}"' in template, (
        "missing time-format declaration"
    )
    assert im_web_config.DEFAULT_TIME_FORMAT == "local"

    # The ledger object has no default either: empty disables the browser, so
    # the template declares it empty rather than naming one deployment's object.
    ledger = im_web_config.ENV_LEDGER_OBJECT
    assert f'{ledger}="${{{ledger}:-}}"' in template, "missing ledger object declaration"

    # The ledger CLI has a code default, so the template declares that spelling
    # rather than an empty value: an empty value would mean the bare name.
    ledger_cli = im_web_config.ENV_LEDGER_CLI
    assert (
        f'{ledger_cli}="${{{ledger_cli}:-{im_web_config.DEFAULT_LEDGER_CLI}}}"' in template
    ), "missing ledger CLI declaration"


def test_listener_env_no_longer_declares_the_im_web_keys():
    """One owner per setting: the web keys live in the im_web template only."""
    listener_env = _read(LISTENER_ENV_PATH)

    for name in (
        "TOPSAILAI_WEIXIN_IM_WEB_HOST",
        "TOPSAILAI_WEIXIN_IM_WEB_PORT",
        "TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES",
        "TOPSAILAI_WEIXIN_IM_WEB_ALLOWED_HOSTS",
    ):
        assert f'{name}="' not in listener_env, (
            f"{name} must live in config/im-web.env, not config/weixin.env"
        )


def test_unit_environment_yields_the_code_defaults(tmp_path):
    """An empty gateway file still starts the channel on the code defaults."""
    env = _run_env(tmp_path, "", _read(WEB_ENV_PATH))

    assert env["TOPSAILAI_WEIXIN_IM_WEB_HOST"] == im_web_config.DEFAULT_HOST
    assert env["TOPSAILAI_WEIXIN_IM_WEB_PORT"] == str(im_web_config.DEFAULT_PORT)
    assert env["TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES"] == str(
        im_web_config.DEFAULT_MAX_MESSAGES
    )
    assert env["TOPSAILAI_WEIXIN_IM_WEB_ALLOWED_HOSTS"] == ",".join(
        im_web_config.DEFAULT_ALLOWED_HOSTS
    )


def test_unit_environment_lets_the_gateway_file_override_the_port(tmp_path):
    """A port set in the gateway file wins over the im_web template's default."""
    gateway_env = 'TOPSAILAI_WEIXIN_IM_WEB_PORT="${TOPSAILAI_WEIXIN_IM_WEB_PORT:-9999}"\n'
    env = _run_env(tmp_path, gateway_env, _read(WEB_ENV_PATH))

    assert env["TOPSAILAI_WEIXIN_IM_WEB_PORT"] == "9999"
    assert env["TOPSAILAI_WEIXIN_IM_WEB_HOST"] == im_web_config.DEFAULT_HOST


def test_unit_environment_lets_an_exported_value_win(tmp_path):
    """An explicit export stays authoritative over both files."""
    env = _run_env(
        tmp_path,
        "",
        _read(WEB_ENV_PATH),
        extra_env={"TOPSAILAI_WEIXIN_IM_WEB_PORT": "9123"},
    )

    assert env["TOPSAILAI_WEIXIN_IM_WEB_PORT"] == "9123"


def test_unit_environment_does_not_leak_the_shell_helpers(tmp_path):
    """PROJECT_DIR and GATEWAY_DIR are shell variables, not exported ones."""
    env = _run_env(tmp_path, "", _read(WEB_ENV_PATH))

    assert "PROJECT_DIR" not in env
    assert "GATEWAY_DIR" not in env


def test_postinst_enables_and_starts_the_unit():
    """Installing the package must leave the channel running."""
    postinst = _read(POSTINST_PATH)

    assert 'UNIT_NAME="topsailai-weixin-im-web.service"' in postinst
    assert 'UNIT_TARGET="/etc/systemd/system/${UNIT_NAME}"' in postinst
    assert "systemctl daemon-reload" in postinst
    assert 'systemctl enable "${UNIT_NAME}"' in postinst
    assert 'systemctl start "${UNIT_NAME}"' in postinst
    assert 'systemctl restart "${UNIT_NAME}"' in postinst
    assert 'systemctl is-active --quiet "${UNIT_NAME}"' in postinst


def test_postinst_runs_as_the_listener_account():
    """The bridge socket is mode 0600, so the channel needs the same account."""
    postinst = _read(POSTINST_PATH)

    assert 'LISTENER_UNIT="/etc/systemd/system/topsailai-weixin.service"' in postinst
    assert "sed -n 's/^User=//p'" in postinst
    assert 'RUN_USER="root"' in postinst
    assert "getent passwd" in postinst


def _run_legacy_migration(tmp_path, legacy_env: str):
    """Run postinst's legacy-conffile migration against temporary directories.

    The migration block is cut out of the real postinst, so the test exercises
    the shipped code rather than a copy of it. Only the paths are redirected.

    Args:
        tmp_path: The pytest temporary directory.
        legacy_env (str | None): Content of the old config/weixin-web.env, or
            None when the old package was never installed.

    Returns:
        tuple: The new conffile content and the migration log output.
    """
    postinst = _read(POSTINST_PATH)
    start = postinst.index("function legacy_value()")
    end = postinst.index("\nmigrate_legacy_env\n")
    block = postinst[start:end]

    legacy_dir = tmp_path / "legacy"
    install_dir = tmp_path / "install"
    (legacy_dir / "config").mkdir(parents=True)
    (install_dir / "config").mkdir(parents=True)
    if legacy_env is not None:
        (legacy_dir / "config" / "weixin-web.env").write_text(legacy_env, encoding="utf-8")
    env_file = install_dir / "config" / "im-web.env"
    env_file.write_text(_read(WEB_ENV_PATH), encoding="utf-8")

    script = (
        "set -euo pipefail\n"
        f'INSTALL_DIR="{install_dir}"\n'
        f'LEGACY_DIR="{legacy_dir}"\n'
        'LEGACY_ENV="${LEGACY_DIR}/config/weixin-web.env"\n'
        'ENV_FILE="${INSTALL_DIR}/config/im-web.env"\n'
        'function log() { echo "[topsailai-weixin-im-web] $*"; }\n'
        + block
        + "\nmigrate_legacy_env\n"
    )
    result = subprocess.run(
        ["/bin/bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return env_file.read_text(encoding="utf-8"), result.stdout


def test_postinst_migrates_the_operator_values_from_the_old_conffile(tmp_path):
    """An operator's edited values must survive the rename of the conffile."""
    legacy = (
        'TOPSAILAI_WEIXIN_WEB_HOST="${TOPSAILAI_WEIXIN_WEB_HOST:-192.0.2.10}"\n'
        'TOPSAILAI_WEIXIN_WEB_PORT="${TOPSAILAI_WEIXIN_WEB_PORT:-8791}"\n'
        'TOPSAILAI_WEIXIN_WEB_MAX_MESSAGES="${TOPSAILAI_WEIXIN_WEB_MAX_MESSAGES:-50}"\n'
        'TOPSAILAI_WEIXIN_WEB_ALLOWED_HOSTS="${TOPSAILAI_WEIXIN_WEB_ALLOWED_HOSTS:-192.0.2.10,localhost}"\n'
        'TOPSAILAI_WEIXIN_WEB_UPLOAD_DIR="${TOPSAILAI_WEIXIN_WEB_UPLOAD_DIR:-}"\n'
    )

    migrated, output = _run_legacy_migration(tmp_path, legacy)

    assert 'TOPSAILAI_WEIXIN_IM_WEB_HOST="192.0.2.10"' in migrated
    assert 'TOPSAILAI_WEIXIN_IM_WEB_PORT="8791"' in migrated
    assert 'TOPSAILAI_WEIXIN_IM_WEB_ALLOWED_HOSTS="192.0.2.10,localhost"' in migrated
    # A value equal to the template default keeps its default line.
    assert 'TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES="${TOPSAILAI_WEIXIN_IM_WEB_MAX_MESSAGES:-50}"' in migrated
    assert 'TOPSAILAI_WEIXIN_IM_WEB_UPLOAD_DIR="${TOPSAILAI_WEIXIN_IM_WEB_UPLOAD_DIR:-}"' in migrated
    # Only key names are logged, never the operator's values.
    assert "TOPSAILAI_WEIXIN_IM_WEB_HOST" in output
    assert "192.0.2.10" not in output


def test_postinst_migration_is_a_no_op_without_the_old_conffile(tmp_path):
    """A fresh install has no old conffile, so the template stays untouched."""
    migrated, output = _run_legacy_migration(tmp_path, None)

    assert migrated == _read(WEB_ENV_PATH)
    assert "migrating" not in output


def test_postinst_retires_the_legacy_unit_before_starting_the_new_one():
    """A legacy unit left active would hold the port the new unit binds."""
    postinst = _read(POSTINST_PATH)

    assert 'LEGACY_UNIT_NAME="topsailai-weixin-web.service"' in postinst
    assert 'systemctl stop "${LEGACY_UNIT_NAME}"' in postinst
    assert 'systemctl disable "${LEGACY_UNIT_NAME}"' in postinst
    assert 'rm -f "${LEGACY_UNIT_TARGET}"' in postinst
    assert postinst.index("retire_legacy_unit") < postinst.index(
        'systemctl start "${UNIT_NAME}"'
    )


def test_postinst_renders_every_placeholder():
    """A placeholder left in the installed unit would break the service."""
    postinst = _read(POSTINST_PATH)
    unit = _read(UNIT_PATH)

    placeholders = set(re.findall(r"__[A-Z_]+__", unit))
    assert placeholders, "the unit template carries no placeholder"
    for placeholder in placeholders:
        assert placeholder in postinst, f"postinst does not substitute {placeholder}"


def test_prerm_stops_and_removes_the_unit_on_remove():
    """A unit that outlives its package fails at every boot."""
    prerm = _read(PRERM_PATH)

    assert "remove|purge|deconfigure)" in prerm
    assert 'systemctl stop "${UNIT_NAME}"' in prerm
    assert 'systemctl disable "${UNIT_NAME}"' in prerm
    assert 'rm -f "${UNIT_TARGET}"' in prerm
    assert "systemctl daemon-reload" in prerm


def test_prerm_leaves_the_unit_alone_on_upgrade():
    """An upgrade restarts the service in postinst, so prerm must not stop it."""
    prerm = _read(PRERM_PATH)

    upgrade_branch = prerm.split("upgrade|failed-upgrade", 1)[1]
    assert "systemctl stop" not in upgrade_branch.split("esac", 1)[0]


def test_makefile_builds_the_im_web_package_separately():
    """The im_web package has its own staging tree, deb and verify target."""
    makefile = _read(MAKEFILE_PATH)

    assert f"IM_WEB_PACKAGE := {IM_WEB_PACKAGE}" in makefile
    assert "IM_WEB_INSTALL_DIR := /opt/$(IM_WEB_PACKAGE)" in makefile
    assert "package-im-web:" in makefile
    assert "deb-im-web: package-im-web" in makefile
    assert "verify-im-web-package: deb-im-web" in makefile
    assert "deploy-im-web: verify-im-web-package" in makefile


def test_makefile_im_web_payload_carries_the_channel_and_its_bridge_client():
    """The channel imports the shared bridge client, so it must ship with it."""
    makefile = _read(MAKEFILE_PATH)
    channel_payload = makefile.split("PAYLOAD_IM_WEB :=", 1)[1].split("\n\n", 1)[0]
    web_payload = makefile.split("IM_WEB_PAYLOAD :=", 1)[1].split("\n\n", 1)[0]

    for path in (
        "endpoints/im_web/im_web_config.py",
        "endpoints/im_web/im_web_bridge.py",
        "endpoints/im_web/im_web_ledger.py",
        "endpoints/im_web/im_web_media.py",
        "endpoints/im_web/im_web_page.py",
        "endpoints/im_web/im_web_page_parser.py",
        "endpoints/im_web/im_web_page_script.py",
        "endpoints/im_web/im_web_page_style.py",
        "endpoints/im_web/im_web_server.py",
    ):
        assert path in channel_payload, f"{path} missing from PAYLOAD_IM_WEB"
    assert "$(PAYLOAD_IM_WEB)" in web_payload
    for path in (
        "plugin_weixin/weixin_bridge.py",
        "config/im-web.env",
        "deploy/topsailai-weixin-im-web.service",
    ):
        assert path in web_payload, f"{path} missing from IM_WEB_PAYLOAD"


def test_listener_payload_no_longer_ships_the_im_web_channel():
    """The channel has one owner: installing the listener ships no second process."""
    makefile = _read(MAKEFILE_PATH)
    payload_line = next(
        line for line in makefile.splitlines() if line.startswith("PAYLOAD :=")
    )

    assert "$(PAYLOAD_IM_WEB)" not in payload_line


def test_rendered_unit_passes_systemd_analyze(tmp_path):
    """The rendered unit must be accepted by systemd itself."""
    analyze = shutil.which("systemd-analyze")
    if analyze is None:
        pytest.skip("systemd-analyze is not installed")

    rendered = _read(UNIT_PATH)
    for placeholder, value in (
        ("__IM_WEB_DIR__", IM_WEB_INSTALL_DIR),
        ("__LISTENER_DIR__", "/opt/topsailai-weixin"),
        ("__GATEWAY_DIR__", "/var/lib/topsailai/gateway/topsailai-weixin"),
        ("__USER__", "root"),
        ("__HOME__", "/var/lib/topsailai"),
        ("__TOPSAILAI_BIN_DIR__", "/topsailai/bin"),
    ):
        rendered = rendered.replace(placeholder, value)
    unit_file = tmp_path / UNIT_NAME
    unit_file.write_text(rendered, encoding="utf-8")

    result = subprocess.run(
        [analyze, "verify", str(unit_file)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
