#!/usr/bin/env python3
"""Disposable release gate.

Default: offline static checks in a disposable snapshot (no lifecycle commands).
--live --dsn ... --embed-url ...: prints a plan only (exit 2).
--live --dsn ... --embed-url ... --execute: runs the install/verify/uninstall/
reinstall lifecycle in a temporary venv and temporary HOME against a derived,
release-gate-only Docker database. The operator's Hermes home, :5450 dev stack,
:5452 installed stack and :11434 Ollama are never targeted.

Child stdout/stderr are withheld unless --log-dir is given (operator-chosen,
local, may contain disposable-test secrets).
"""
from __future__ import annotations

import argparse
import configparser
import os
import re
import shutil
import subprocess
import sys
import tempfile
from email.parser import Parser
from pathlib import Path
from typing import TextIO
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile


class GateError(Exception):
    """A safe-to-display gate failure."""


OPERATOR_PORTS = {5450, 5452}
OPERATOR_EMBED_PORT = 11434


def validate_live_dsn(dsn: str) -> None:
    """Accept only explicit single-host URI targets with release-gate names.

    Queries/fragments are forbidden: libpq options can override the URL host,
    database or port, or read credentials from a caller's service/pass file.
    """
    message = "Live mode requires an isolated loopback DSN with an explicit safe port and release-gate database"
    try:
        parsed = urlsplit(dsn)
        database = unquote(parsed.path.removeprefix("/"))
        valid = (
            parsed.scheme in {"postgres", "postgresql"}
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.port is not None
            and 0 < parsed.port <= 65535
            and parsed.port not in OPERATOR_PORTS
            and not parsed.query
            and not parsed.fragment
            and not any(c.isspace() for c in dsn)
            and re.fullmatch(r"hermes_release_gate_[a-z0-9_]+", database)
            and len(database) <= 63
        )
    except (ValueError, TypeError):
        raise ValueError(message) from None
    if not valid:
        raise ValueError(message)


def validate_embed_url(url: str) -> None:
    """The embedding endpoint must be an isolated loopback Ollama, not the operator's."""
    message = "Live mode requires an isolated loopback embed URL on a port other than the operator's Ollama (11434)"
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.port is not None
            and parsed.port != OPERATOR_EMBED_PORT
            and not parsed.query
            and not parsed.fragment
            and not any(c.isspace() for c in url)
        )
    except (ValueError, TypeError):
        raise ValueError(message) from None
    if not valid:
        raise ValueError(message)


def derived_compose_names(dsn: str) -> tuple[str, str, str]:
    """Mirror of install_cli.release_gate_target: (project, container, volume)."""
    database = unquote(urlsplit(dsn).path.removeprefix("/"))
    project = "hermes-release-gate-" + database.removeprefix("hermes_release_gate_").replace("_", "-")
    return project, f"{project}-postgres", f"{project}_pgdata"


REQUIRED_WHEEL_MEMBERS = (
    "hermes_librarian/_bundle/build_info.json",
    "hermes_librarian/_bundle/docker/Dockerfile",
    "hermes_librarian/_bundle/sql/migrations/V1__vector_age.sql",
    "hermes_librarian/_bundle/scripts/migrate.py",
    "hermes_librarian/_bundle/skills/hermes-librarian-setup/SKILL.md",
    "hermes_librarian/_bundle/modules/reference/manifest.yaml",
)


_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]|[A-Za-z0-9]")
_SPECIFIER_CLAUSE = re.compile(r"(===?|~=|!=|<=?|>=?)[^,;\s]+")


def _requirement_parts(raw: str) -> tuple[str, str, bool]:
    """Split a Requires-Dist value into (PEP 503 name, specifier, has marker).

    Stdlib-only by design: this module also runs in bare CI interpreters (the
    wheel job's host python) where ``packaging`` is not installed, so the split
    inspection cannot import it. The parse is fail-closed — anything that does
    not match the PEP 508 shape raises ValueError, as ``packaging`` would —
    and the specifier is returned whitespace-free, matching
    ``str(SpecifierSet)`` for the values setuptools writes.
    """
    head, semicolon, marker = raw.partition(";")
    if semicolon and not marker.strip():
        raise ValueError(f"requirement has an empty marker: {raw!r}")
    text = head.strip()
    match = _REQUIREMENT_NAME.match(text)
    if match is None:
        raise ValueError(f"unparseable requirement: {raw!r}")
    name = re.sub(r"[-_.]+", "-", match.group(0)).lower()
    rest = text[match.end():].strip()
    if rest.startswith("["):
        closing = rest.find("]")
        if closing < 0:
            raise ValueError(f"unparseable requirement extras: {raw!r}")
        rest = rest[closing + 1:].strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1].strip()
    if rest.startswith("@"):
        specifier = ""  # direct URL reference: no version specifier
    else:
        specifier = re.sub(r"\s+", "", rest)
        if specifier and not all(
            _SPECIFIER_CLAUSE.fullmatch(clause) for clause in specifier.split(",")
        ):
            raise ValueError(f"unparseable requirement specifier: {raw!r}")
    return name, specifier, bool(semicolon)


def inspect_split_wheels(paths: list[Path]) -> tuple[Path, Path]:
    """Validate artifact ownership, exact dependency and core independence."""
    if len(paths) != 2:
        raise ValueError("expected exactly two built wheels")
    artifacts = {}
    for path in paths:
        with ZipFile(path) as archive:
            names = archive.namelist()
            metadata = [n for n in names if n.endswith(".dist-info/METADATA")]
            if len(metadata) != 1:
                raise ValueError("wheel requires one distribution metadata file")
            info = Parser().parsestr(archive.read(metadata[0]).decode())
            name = info["Name"]
            if name not in {"castellan-mem", "hermes-librarian"} or name in artifacts:
                raise ValueError("unexpected or duplicate wheel distribution")
            payload = {n for n in names if not n.endswith("/") and ".dist-info/" not in n}
            prefixes = ("castellan_mem/",) if name == "castellan-mem" else ("hermes_librarian/", "hermes_memory/")
            if not payload or any(not n.startswith(prefixes) for n in payload):
                raise ValueError("wheel contains files outside its owned packages")
            artifacts[name] = (path, info, payload)
    core, adapter = artifacts["castellan-mem"], artifacts["hermes-librarian"]
    if core[2] & adapter[2]:
        raise ValueError("wheel payloads overlap")
    if core[1]["Version"] != adapter[1]["Version"]:
        raise ValueError("core and adapter versions differ")
    requirements = [_requirement_parts(raw) for raw in adapter[1].get_all("Requires-Dist", [])]
    pins = [parts for parts in requirements if parts[0] == "castellan-mem"]
    if len(pins) != 1 or pins[0][2] or pins[0][1] != "==" + core[1]["Version"]:
        raise ValueError("adapter must pin the exact core version")
    for raw in core[1].get_all("Requires-Dist", []):
        if _requirement_parts(raw)[0] in {"hermes-librarian", "hermes-agent", "hermes-memory"}:
            raise ValueError("core depends on a Hermes distribution")
    required = {"castellan_mem/__init__.py", "castellan_mem/_bundle/build_info.json",
                "castellan_mem/_bundle/sql/migrations/V1__vector_age.sql",
                "castellan_mem/_bundle/modules/reference/manifest.yaml"}
    if not required <= core[2]:
        raise ValueError("core wheel lacks runtime assets")
    with ZipFile(core[0]) as archive:
        for name in archive.namelist():
            if not name.endswith(".dist-info/entry_points.txt"):
                continue
            entries = configparser.ConfigParser()
            entries.read_string(archive.read(name).decode("utf-8"))
            # Stage 4 adds one core-owned CLI, not host registration. Reject
            # every other group/name/target, including mixed valid/host entries.
            if (entries.defaults() or entries.sections() != ["console_scripts"]
                    or dict(entries["console_scripts"]) != {
                        "castellan-mem": "castellan_mem.db_cli:main"}):
                raise ValueError("core wheel must not register adapter or unowned entry points")
    inspect_wheel(adapter[0])
    return core[0], adapter[0]


CORE_SMOKE = r"""
import importlib.abc
import sys
class NoHermes(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'hermes_librarian', 'hermes_memory', 'hermes_agent', 'castellan'}:
            raise ImportError('core attempted a host import: ' + fullname)
sys.meta_path.insert(0, NoHermes())
import castellan_mem
from castellan_mem import open_castellan
assert callable(open_castellan)
assert castellan_mem.__file__
assert not any(n.startswith(('hermes_librarian', 'hermes_memory', 'hermes_agent')) for n in sys.modules)
print('PASS isolated core import')
"""


def inspect_wheel(path: Path) -> None:
    """Fail if the artifact loses provider discovery or lifecycle commands."""
    with ZipFile(path) as archive:
        metadata = [n for n in archive.namelist() if n.endswith(".dist-info/entry_points.txt")]
        if len(metadata) != 1:
            raise ValueError("wheel requires one provider entry-point metadata file")
        config = configparser.ConfigParser()
        config.read_string(archive.read(metadata[0]).decode())
        if dict(config.items("hermes_agent.memory_providers")) != {
            "hermes-librarian": "hermes_librarian:register",
            "hybrid-age": "hermes_librarian:register",
        }:
            raise ValueError("wheel provider discovery contract is invalid")
        expected = {f"{prefix}-{name}" for prefix in ("hermes-librarian", "hermes-memory")
                    for name in ("install", "uninstall", "verify")}
        if not config.has_section("console_scripts") or not expected <= set(config["console_scripts"]):
            raise ValueError("wheel console lifecycle entry points are missing")
        if "hermes_librarian/__init__.py" not in archive.namelist():
            raise ValueError("wheel provider package is missing")
        if "hermes_memory/__init__.py" not in archive.namelist():
            raise ValueError("wheel compatibility package hermes_memory is missing")
        missing = [name for name in REQUIRED_WHEEL_MEMBERS if name not in archive.namelist()]
        if missing:
            # Without these the installer cannot run outside a Git checkout.
            raise ValueError("wheel lacks bundled install assets")


_PYTEST_OUTCOME = re.compile(r"^(FAILED|ERROR) (\S+)")
_SENSITIVE = re.compile(r"://|@|password=|passwd=", re.IGNORECASE)


def failure_node_ids(result) -> list[str]:
    """Pytest FAILED/ERROR node ids from a failed child, without assertion text.

    Child output stays withheld for privacy; only the outcome word and the node id are
    printed, and a node id that looks like a credential or URL is dropped.
    """
    ids: list[str] = []
    for stream in (getattr(result, "stdout", "") or "", getattr(result, "stderr", "") or ""):
        for line in stream.splitlines():
            m = _PYTEST_OUTCOME.match(line.strip())
            if m and not _SENSITIVE.search(m.group(2)):
                entry = f"{m.group(1)} {m.group(2)}"
                if entry not in ids:
                    ids.append(entry)
    return ids


def subprocess_runner(argv: list[str], *, cwd: Path, env: dict[str, str]):
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def _stage_source(repo: Path, destination: Path) -> None:
    # Do not copy .env, arbitrary operator files, Git internals or linked paths.
    # ui, legacy, and desktop-plugins are read by the unit suite
    # (explorer version, graph_extractor, Graph page). .gitignore is read
    # by the LongMemEval artifact-exception check.
    allowed = {
        "src", "tests", "scripts", "sql", "docs", ".github", "skills", "docker",
        "ui", "legacy", "desktop-plugins", "modules", "launch", "packaging",
    }
    allowed |= {
        "pyproject.toml", "setup.py", "MANIFEST.in", "hermes_build_info.py", "README.md",
        "RELEASE_CRITERIA.md", "RELEASING.md", "CONTRIBUTING.md", "AGENTS.md", "LICENSE",
        ".env.example", ".gitignore",
    }
    ignored = shutil.ignore_patterns(
        "__pycache__", "*.egg-info", ".env", ".env.local", ".venv", "node_modules",
    )

    def ignore(directory, names):
        return set(ignored(directory, names)) | {
            name for name in names if (Path(directory) / name).is_symlink()
            or (name.startswith(".env") and name != ".env.example")
        }

    destination.mkdir()
    for name in sorted(allowed):
        source = repo / name
        if source.is_symlink():
            continue
        if source.is_dir():
            shutil.copytree(source, destination / name, ignore=ignore)
        elif source.is_file():
            shutil.copy2(source, destination / name)


def _git_snapshot_commands() -> list[tuple[str, list[str]]]:
    return [
        ("disposable Git init", ["git", "-c", "init.templateDir=", "init", "-b", "release-gate"]),
        ("disposable Git snapshot", ["git", "add", "."]),
        ("disposable Git commit", ["git", "-c", "user.name=github-actions[bot]", "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "-c", "commit.gpgsign=false", "commit", "-m", "Disposable release gate snapshot"]),
    ]


def run_static(repo: Path, *, runner=subprocess_runner, output: TextIO = sys.stdout) -> int:
    """Execute static checks through an injectable runner, never lifecycle tools."""
    with tempfile.TemporaryDirectory(prefix="hermes-release-gate-") as temporary:
        root = Path(temporary)
        home = root / "home"
        hermes_home = home / ".hermes"
        hermes_home.mkdir(parents=True)
        source = root / "source"
        _stage_source(repo, source)
        env = {
            "PATH": os.defpath, "HOME": str(home), "HERMES_HOME": str(hermes_home),
            "LANG": "C.UTF-8", "PYTHONPATH": str(source / "src"),
            "PYTHONNOUSERSITE": "1", "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_CONFIG_FILE": os.devnull,
            "XDG_CACHE_HOME": str(home / ".cache"), "TMPDIR": str(root),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        }
        python = sys.executable
        dist = root / "dist"
        commands = _git_snapshot_commands() + [
            ("pytest (non-integration; no migrations)", [python, "-m", "pytest", "-q"]),
            ("ruff (CI release scope)", [python, "-m", "ruff", "check", "src", "tests", "scripts/release_gate.py"]),
            ("mypy (declared scope)", [python, "-m", "mypy"]),
            ("stage standalone core", [python, "packaging/build_core.py", "--output", str(root / "core")]),
            ("core wheel (offline)", [python, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "--wheel-dir", str(dist), str(root / "core")]),
            ("wheel (offline)", [python, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "--wheel-dir", str(dist), "."]),
        ]
        print("Static gate: disposable source, HOME and Hermes home; child output withheld for privacy.", file=output)

        def run(label, argv, env_override=None):
            print(f"RUN {label}", file=output, flush=True)
            try:
                result = runner(argv, cwd=source, env=env_override or env)
            except OSError:
                raise GateError("command could not start") from None
            print(f"{'PASS' if result.returncode == 0 else 'FAIL'} {label}: exit {result.returncode}", file=output, flush=True)
            if result.returncode and label.startswith("pytest"):
                for entry in failure_node_ids(result):
                    print(f"  {entry}", file=output, flush=True)
            return result.returncode

        try:
            for label, argv in commands:
                status = run(label, argv)
                if status:
                    return status
            core_wheel, adapter_wheel = inspect_split_wheels(list(dist.glob("*.whl")))
            core_smoke = (
                "import sys; sys.path.insert(0, " + repr(str(core_wheel)) + "); " + CORE_SMOKE
                + "\nassert castellan_mem.__file__.startswith(" + repr(str(core_wheel)) + ")\n"
            )
            status = run("isolated core import", [python, "-I", "-c", core_smoke])
            if status:
                return status
            site = root / "installed"
            status = run("install local split wheels (offline)", [python, "-m", "pip", "install", "--no-index", "--no-deps", "--target", str(site), str(core_wheel), str(adapter_wheel)])
            if status:
                return status
            print("PASS wheel entry-point metadata", file=output)
            # A fresh interpreter imports from the artifact, not the source tree.
            smoke = (
                "import sys; sys.path.insert(0, " + repr(str(site)) + "); "
                "import hermes_librarian, castellan_mem; "
                "assert castellan_mem.__file__.startswith(" + repr(str(site)) + "); "
                "assert hermes_librarian.__file__.startswith(" + repr(str(site)) + "); "
                "providers=[]; "
                "ctx=type('Context', (), {'register_memory_provider': lambda self, p: providers.append(p)})(); "
                "hermes_librarian.register(ctx); "
                "assert len(providers)==1; "
                "assert type(providers[0]).__name__=='HermesLibrarianMemoryProvider' "
                "# provider-registration"
            )
            # Construction only loads configuration (no connection). Supply a
            # non-listening placeholder so the fail-closed DSN check is satisfied
            # without any real target.
            smoke_env = {**env, "HYBRID_AGE_DSN": "postgresql://127.0.0.1:1/hermes_release_gate_smoke"}
            status = run("wheel provider registration", [python, "-I", "-c", smoke], env_override=smoke_env)
            if status:
                return status
        except (GateError, ValueError, configparser.Error, OSError):
            print("FAIL gate artifact/check setup (details withheld for privacy)", file=output)
            return 1
        print("PASS static release checks; no live lifecycle or level-6 evidence.", file=output)
        return 0


class _Checks:
    """Printed, recorded boolean assertions over the disposable run."""

    def __init__(self, output: TextIO) -> None:
        self.output = output
        self.failed: list[str] = []

    def __call__(self, label: str, ok: bool) -> bool:
        print(f"{'PASS' if ok else 'FAIL'} check: {label}", file=self.output, flush=True)
        if not ok:
            self.failed.append(label)
        return ok


def _live_env(root: Path, hermes_bin_dir: Path) -> dict[str, str]:
    home = root / "home"
    env = {
        "PATH": os.pathsep.join([str(hermes_bin_dir), os.defpath]),
        "HOME": str(home), "HERMES_HOME": str(home / ".hermes"),
        "LANG": "C.UTF-8", "TMPDIR": str(root), "PYTHONNOUSERSITE": "1",
        "XDG_CACHE_HOME": str(home / ".cache"),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    }
    for key in ("DOCKER_HOST", "XDG_RUNTIME_DIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _step(label, argv, *, cwd, env, runner, output, log_dir):
    print(f"RUN {label}", file=output, flush=True)
    try:
        result = runner(argv, cwd=cwd, env=env)
    except OSError:
        print(f"FAIL {label}: command could not start", file=output, flush=True)
        return None
    if log_dir is not None:
        slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
        (log_dir / f"{slug}.log").write_text(f"{result.stdout}\n--- stderr ---\n{result.stderr}\n", encoding="utf-8")
    print(f"{'PASS' if result.returncode == 0 else 'FAIL'} {label}: exit {result.returncode}", file=output, flush=True)
    return result


def live_plan(dsn: str, embed_url: str | None, *, output: TextIO) -> int:
    validate_live_dsn(dsn)
    print("BLOCKED live plan only: isolated DSN accepted [REDACTED]; generated temporary HOME/Hermes home.", file=output)
    print("No commands executed. Re-run with --execute to run the lifecycle. No level-6 evidence.", file=output)
    for step in (
        "Stage a git snapshot of the reviewed tree; create a temporary venv.",
        "install: venv python -m hermes_librarian.install_cli --ref HEAD --release-gate-target --dsn [REDACTED] --embed-url <isolated-loopback>",
        "verify: venv python -m hermes_librarian.verify --dsn [REDACTED] --require-embed",
        "hermes memory status (temporary HOME) must report hybrid-age.",
        "uninstall --keep-db: plugin/config/env ownership removed; database volume retained.",
        "reinstall and verify; hermes memory status again.",
        "uninstall --force: all run-owned plugin, config, env, container and volume removed.",
    ):
        print(f"PLANNED (not executed): {step}", file=output)
    print("NOT COVERED: Hermes recall of seeded facts across restart (needs a configured chat model) "
          "and owned-service restart; the gate asserts provider status, not recall.", file=output)
    print(f"Embed URL for --execute must be isolated loopback, not port {OPERATOR_EMBED_PORT}; "
          "provisioning the isolated Ollama and Postgres image is an operator step.", file=output)
    return 2


def live_run(dsn: str, embed_url: str, *, repo: Path, runner=subprocess_runner,
             output: TextIO = sys.stdout, log_dir: Path | None = None) -> int:
    validate_live_dsn(dsn)
    validate_embed_url(embed_url)
    hermes_bin = shutil.which("hermes")
    if hermes_bin is None:
        print("FAIL live preflight: hermes CLI not found on PATH", file=output)
        return 1
    project, container, volume = derived_compose_names(dsn)
    password = urlsplit(dsn).password or ""
    checks = _Checks(output)
    print("Live lifecycle: temporary HOME and venv; release-gate-only database; operator services untouched.", file=output)

    with tempfile.TemporaryDirectory(prefix="hermes-release-gate-live-") as tmp:
        root = Path(tmp)
        home = root / "home"
        (home / ".hermes").mkdir(parents=True)
        hermes_home = home / ".hermes"
        env = _live_env(root, Path(hermes_bin).parent)
        source = root / "source"
        venv_python = root / "venv" / "bin" / "python"
        plugin_dir = hermes_home / "plugins" / "hybrid-age"
        state_file = hermes_home / "hermes-memory-install.json"
        env_file = hermes_home / ".env"
        config_file = hermes_home / "config.yaml"

        def step(label, argv, *, cwd=root, extra=None):
            return _step(label, argv, cwd=cwd, env={**env, **(extra or {})}, runner=runner,
                         output=output, log_dir=log_dir)

        def container_exists() -> bool:
            result = runner(["docker", "container", "inspect", container], cwd=root, env=env)
            return result.returncode == 0

        def volume_exists() -> bool:
            result = runner(["docker", "volume", "inspect", volume], cwd=root, env=env)
            return result.returncode == 0

        def installed_checks(prefix: str) -> None:
            checks(f"{prefix}: plugin directory present", plugin_dir.is_dir())
            checks(f"{prefix}: ownership record present", state_file.is_file())
            checks(f"{prefix}: config records hybrid_age block", config_file.is_file() and "hybrid_age" in config_file.read_text())
            if state_file.is_file() and password:
                checks(f"{prefix}: ownership record holds no password", password not in state_file.read_text())

        def removed_checks(prefix: str, *, keep_db: bool) -> None:
            checks(f"{prefix}: plugin directory removed", not plugin_dir.exists())
            checks(f"{prefix}: ownership record removed", not state_file.exists())
            if env_file.is_file():
                text = env_file.read_text()
                checks(f"{prefix}: owned environment values removed", "HYBRID_AGE_DSN" not in text and (not password or password not in text))
            if config_file.is_file():
                checks(f"{prefix}: hybrid_age config block removed", "hybrid_age" not in config_file.read_text())
            checks(f"{prefix}: database container removed", not container_exists())
            checks(f"{prefix}: database volume {'retained' if keep_db else 'removed'}",
                   volume_exists() if keep_db else not volume_exists())

        installer = [str(venv_python), "-m", "hermes_librarian.install_cli", "--ref", "HEAD",
                     "--dsn", dsn, "--embed-url", embed_url, "--embed-model", "nomic-embed-text",
                     "--release-gate-target", "--yes"]
        verify = [str(venv_python), "-m", "hermes_librarian.verify", "--dsn", dsn, "--require-embed"]
        uninstall_keep_db = [str(venv_python), "-m", "hermes_librarian.uninstall_cli", "--force", "--keep-db", "--dsn", dsn]
        uninstall_full = [str(venv_python), "-m", "hermes_librarian.uninstall_cli", "--force", "--dsn", dsn]
        hermes_status = [hermes_bin, "memory", "status"]

        try:
            _stage_source(repo, source)
            for label, argv in _git_snapshot_commands():
                result = step(label, argv, cwd=source)
                if result is None or result.returncode != 0:
                    print("FAIL snapshot: a disposable Git step failed; lifecycle not started", file=output)
                    return 1
            result = step("disposable venv", [sys.executable, "-m", "venv", str(root / "venv")])
            if result is None or result.returncode != 0:
                print("FAIL venv: could not create the disposable interpreter", file=output)
                return 1

            result = step("install (pinned HEAD, release-gate target)", installer, cwd=source,
                          extra={"PYTHONPATH": str(source / "src")})
            checks("install exit 0", result is not None and result.returncode == 0)
            installed_checks("after install")

            result = step("verify (installed package, --require-embed)", verify)
            checks("verify exit 0", result is not None and result.returncode == 0)

            result = step("hermes memory status", hermes_status)
            checks("hermes reports hybrid-age as the memory provider",
                   result is not None and result.returncode == 0 and "hybrid-age" in result.stdout)

            result = step("uninstall --keep-db", uninstall_keep_db)
            checks("uninstall --keep-db exit 0", result is not None and result.returncode == 0)
            removed_checks("after uninstall --keep-db", keep_db=True)

            result = step("reinstall (pinned HEAD, release-gate target)", installer, cwd=source,
                          extra={"PYTHONPATH": str(source / "src")})
            checks("reinstall exit 0", result is not None and result.returncode == 0)
            installed_checks("after reinstall")

            result = step("verify after reinstall", verify)
            checks("verify after reinstall exit 0", result is not None and result.returncode == 0)

            result = step("hermes memory status after reinstall", hermes_status)
            checks("hermes reports hybrid-age after reinstall",
                   result is not None and result.returncode == 0 and "hybrid-age" in result.stdout)

            result = step("uninstall --force (full)", uninstall_full)
            checks("full uninstall exit 0", result is not None and result.returncode == 0)
            removed_checks("after full uninstall", keep_db=False)
        finally:
            # Run-owned cleanup only: Hermes state via the uninstaller, then the exact
            # container/volume names derived from the validated release-gate DSN.
            if state_file.exists():
                step("cleanup: uninstall --force (after failure)", uninstall_full)
            if container_exists():
                step("cleanup: remove run-owned container", ["docker", "rm", "-f", container])
            if volume_exists():
                step("cleanup: remove run-owned volume", ["docker", "volume", "rm", volume])

    if checks.failed:
        print(f"FAIL live lifecycle: {len(checks.failed)} check(s) failed.", file=output)
        return 1
    print("PASS live lifecycle in disposable home; human-observed level-6 evidence still required.", file=output)
    return 0


def main(argv: list[str] | None = None, *, output: TextIO = sys.stdout) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="live lifecycle (plan unless --execute)")
    parser.add_argument("--dsn", help="explicit isolated URI; never echoed")
    parser.add_argument("--embed-url", help="isolated loopback Ollama /v1 URL (not port 11434)")
    parser.add_argument("--execute", action="store_true", help="run the live lifecycle (requires --live and --embed-url)")
    parser.add_argument("--log-dir", type=Path, help="write child transcripts here (operator-chosen; may contain test secrets)")
    args = parser.parse_args(argv)
    if bool(args.dsn) != args.live:
        print("FAIL --live requires --dsn, and --dsn requires --live", file=output)
        return 2
    if args.execute and not (args.live and args.embed_url):
        print("FAIL --execute requires --live and --embed-url", file=output)
        return 2
    if args.live:
        try:
            if not args.execute:
                return live_plan(args.dsn, args.embed_url, output=output)
            if args.log_dir is not None:
                args.log_dir.mkdir(parents=True, exist_ok=True)
            return live_run(args.dsn, args.embed_url, repo=Path(__file__).resolve().parents[1],
                            output=output, log_dir=args.log_dir)
        except ValueError:
            print("FAIL live target is not explicitly isolated; DSN withheld", file=output)
            return 2
    return run_static(Path(__file__).resolve().parents[1], output=output)


if __name__ == "__main__":
    raise SystemExit(main())
