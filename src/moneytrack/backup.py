"""Encrypted database backups with a verified restore.

``mysqldump`` output is piped straight into ``age`` encryption, so an unencrypted dump
never touches the disk. Every external program is started with an argument list (no
shell), and the database password is passed in the ``MYSQL_PWD`` environment variable,
never on a command line.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import stat

# Only argument lists are used and never a shell.
import subprocess  # noqa: S404  # nosec B404
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from moneytrack.config import DATABASE_NAME_PATTERN, AdminConfig
from moneytrack.errors import BackupError


# SQL templates. The only substituted values are MySQL identifiers that have
# already passed through _identifier(), which is the real injection control.
_TABLES_SQL = (
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema = '{schema}' AND table_type = 'BASE TABLE' "
    "ORDER BY table_name"
)
_COUNT_SQL = "SELECT COUNT(*) FROM `{schema}`.`{name}`"
_TRIGGERS_SQL = (
    "SELECT COUNT(*) FROM information_schema.triggers "
    "WHERE trigger_schema = '{schema}'"
)

# Classic X25519 recipient (62 characters) or post-quantum hybrid recipient
# (age1pq1..., about 1,950 characters, age 1.3 and later). The upper bound stops
# an oversized value reaching the command line of the age subprocess.
_CLASSIC_RECIPIENT = r"age1[0-9a-z]{58}"
_POST_QUANTUM_RECIPIENT = r"age1pq1[0-9a-z]{1800,2200}"
RECIPIENT_PATTERN = re.compile(rf"(?:{_CLASSIC_RECIPIENT}|{_POST_QUANTUM_RECIPIENT})")
BACKUP_NAME = re.compile(r"moneytrack-\d{8}T\d{6}Z\.sql\.age")
IDENTIFIER = re.compile(r"[A-Za-z0-9_]{1,64}")
DEFAULT_KEEP = 7
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
TOOL_TIMEOUT_SECONDS = 3600


@dataclass(frozen=True, slots=True)
class TableCounts:
    tables: dict[str, int]
    triggers: int


@dataclass(frozen=True, slots=True)
class VerifyResult:
    ok: bool
    drift: bool
    restored: dict[str, int]
    live: dict[str, int]
    differences: list[str]


# Command construction (pure, so it can be tested without running anything)


def _tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise BackupError(f"{name} is not installed or not on the PATH")
    return path


def validate_recipient(recipient: str) -> str:
    if not RECIPIENT_PATTERN.fullmatch(recipient.strip()):
        raise BackupError("The recipient must be an age public key starting with age1")
    return recipient.strip()


def _ssl_flags(cfg: AdminConfig) -> list[str]:
    if cfg.ssl_disabled:
        return ["--ssl-mode=DISABLED"]
    if cfg.ssl_ca:
        return ["--ssl-mode=VERIFY_IDENTITY", f"--ssl-ca={cfg.ssl_ca}"]
    return ["--ssl-mode=REQUIRED"]


def mysql_tool_command(
    tool: str, cfg: AdminConfig, docker_service: str | None = None
) -> list[str]:
    """Build the start of a ``mysql`` or ``mysqldump`` command. No password in it."""
    if docker_service is not None:
        if not IDENTIFIER.fullmatch(docker_service.replace("-", "_")):
            raise BackupError("The Docker service name is not valid")
        # Inside the container the server is local, so no host, port or TLS flags.
        return [
            _tool("docker"), "compose", "exec", "-T", "-e", "MYSQL_PWD",
            docker_service, tool, "--user", cfg.user,
        ]  # fmt: skip
    return [
        _tool(tool), "--host", cfg.host, "--port", str(cfg.port),
        "--user", cfg.user, *_ssl_flags(cfg),
    ]  # fmt: skip


def dump_command(cfg: AdminConfig, docker_service: str | None = None) -> list[str]:
    return [
        *mysql_tool_command("mysqldump", cfg, docker_service),
        "--single-transaction", "--routines", "--triggers", "--no-tablespaces",
        "--set-gtid-purged=OFF", cfg.name,
    ]  # fmt: skip


def client_command(
    cfg: AdminConfig, database: str | None, docker_service: str | None = None
) -> list[str]:
    command = mysql_tool_command("mysql", cfg, docker_service)
    return command + ([database] if database else [])


def process_env(cfg: AdminConfig) -> dict[str, str]:
    """The password travels in the environment of the child process only."""
    return {**os.environ, "MYSQL_PWD": cfg.password}


# Backup folder and file handling


def prepare_directory(directory: Path) -> Path:
    """Create the backup folder as 0700, or refuse one that others can read."""
    if directory.is_symlink():
        raise BackupError("The backup folder must not be a symbolic link")
    if not directory.exists():
        directory.mkdir(mode=PRIVATE_DIR_MODE, parents=False)
        directory.chmod(PRIVATE_DIR_MODE)  # ignore a restrictive umask difference
    if not directory.is_dir():
        raise BackupError("The backup path is not a folder")
    if stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise BackupError(
            "The backup folder must not be accessible by others (chmod 700)"
        )
    return directory


def backup_filename(now: datetime) -> str:
    return f"moneytrack-{now.astimezone(UTC):%Y%m%dT%H%M%SZ}.sql.age"


def select_for_deletion(names: list[str], keep: int) -> list[str]:
    """Return the oldest backup names beyond ``keep`` (names sort by timestamp)."""
    if keep < 1:
        raise BackupError("Keep at least one backup")
    ours = sorted(name for name in names if BACKUP_NAME.fullmatch(name))
    return ours[:-keep] if len(ours) > keep else []


def rotate(directory: Path, keep: int) -> int:
    doomed = select_for_deletion([p.name for p in directory.iterdir()], keep)
    for name in doomed:
        (directory / name).unlink()
    return len(doomed)


def _check_identity_file(identity: Path) -> Path:
    if not identity.is_file():
        raise BackupError("The age identity file was not found")
    if stat.S_IMODE(identity.stat().st_mode) & 0o077:
        raise BackupError("The age identity file is a private key: chmod 600 it")
    return identity


# Running pipelines


def _run_pipeline(
    first: list[str],
    second: list[str],
    env: dict[str, str],
    *,
    second_stdout: int,
    first_stdin: int | None = None,
) -> None:
    """Run ``first | second`` without a shell and raise BackupError on any failure."""
    with tempfile.TemporaryFile() as err1, tempfile.TemporaryFile() as err2:
        p1 = subprocess.Popen(  # noqa: S603  # nosec B603
            first, stdin=first_stdin, stdout=subprocess.PIPE, stderr=err1, env=env
        )
        p2 = subprocess.Popen(  # noqa: S603  # nosec B603
            second, stdin=p1.stdout, stdout=second_stdout, stderr=err2, env=env
        )
        if p1.stdout is not None:
            p1.stdout.close()  # let the first process see a broken pipe
        try:
            code2 = p2.wait(timeout=TOOL_TIMEOUT_SECONDS)
            code1 = p1.wait(timeout=60)
        except subprocess.TimeoutExpired as exc:
            p1.kill()
            p2.kill()
            raise BackupError("The backup tools timed out") from exc
        if code1 != 0 or code2 != 0:
            err1.seek(0)
            err2.seek(0)
            detail = (err1.read() + err2.read()).decode("utf-8", "replace").strip()
            raise BackupError(f"A backup tool failed: {detail[:300] or 'no message'}")


def create_backup(
    cfg: AdminConfig,
    directory: Path,
    recipient: str,
    keep: int = DEFAULT_KEEP,
    docker_service: str | None = None,
    now: datetime | None = None,
) -> dict[str, int | str]:
    """Dump the database, encrypt it for ``recipient`` and rotate old backups."""
    recipient = validate_recipient(recipient)
    if keep < 1:
        raise BackupError("Keep at least one backup")
    if not DATABASE_NAME_PATTERN.fullmatch(cfg.name):
        raise BackupError("The database name is not valid")
    directory = prepare_directory(directory)
    final = directory / backup_filename(now or datetime.now(UTC))
    if final.exists():
        raise BackupError(f"{final.name} already exists; wait a second and retry")
    partial = final.with_name(final.name + ".partial")
    command = dump_command(cfg, docker_service)
    encrypt = [_tool("age"), "--encrypt", "--recipient", recipient]

    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    try:
        try:
            _run_pipeline(command, encrypt, process_env(cfg), second_stdout=fd)
        finally:
            os.close(fd)
        if partial.stat().st_size == 0:
            raise BackupError("The backup is empty")
        partial.replace(final)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return {
        "file": final.name,
        "bytes": final.stat().st_size,
        "rotated": rotate(directory, keep),
    }


# Verified restore


def _query(cfg: AdminConfig, sql: str, docker_service: str | None) -> list[list[str]]:
    command = [
        *client_command(cfg, None, docker_service),
        "--batch",
        "--skip-column-names",
        "-e",
        sql,
    ]
    result = subprocess.run(  # noqa: S603  # nosec B603
        command, env=process_env(cfg), capture_output=True, text=True,
        timeout=300, check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise BackupError(f"A database query failed: {result.stderr.strip()[:300]}")
    return [line.split("\t") for line in result.stdout.splitlines() if line]


def _identifier(name: str) -> str:
    """Return ``name`` only if it is a plain identifier, so it is safe inside SQL."""
    if not IDENTIFIER.fullmatch(name):
        raise BackupError("A database or table name is not valid")
    return name


def _tables_sql(database: str) -> str:
    # Identifiers cannot be bound as parameters, so each one passes _identifier() first.
    return _TABLES_SQL.format(schema=_identifier(database))


def _count_sql(database: str, table: str) -> str:
    return _COUNT_SQL.format(schema=_identifier(database), name=_identifier(table))


def _triggers_sql(database: str) -> str:
    return _TRIGGERS_SQL.format(schema=_identifier(database))


def table_counts(
    cfg: AdminConfig, database: str, docker_service: str | None
) -> TableCounts:
    """Row count of every base table, plus the number of triggers."""
    names = [row[0] for row in _query(cfg, _tables_sql(database), docker_service)]
    counts = {
        name: int(_query(cfg, _count_sql(database, name), docker_service)[0][0])
        for name in names
    }
    triggers = int(_query(cfg, _triggers_sql(database), docker_service)[0][0])
    return TableCounts(counts, triggers)


def compare_counts(restored: TableCounts, live: TableCounts) -> list[str]:
    differences = []
    for name in sorted(set(restored.tables) | set(live.tables)):
        a, b = restored.tables.get(name), live.tables.get(name)
        if a != b:
            differences.append(f"{name}: backup has {a}, database has {b}")
    if restored.triggers != live.triggers:
        differences.append(
            f"triggers: backup has {restored.triggers}, database has {live.triggers}"
        )
    return differences


def verify_backup(
    cfg: AdminConfig,
    backup_file: Path,
    identity: Path,
    docker_service: str | None = None,
    allow_drift: bool = False,
) -> VerifyResult:
    """Restore ``backup_file`` into a scratch database and compare it with the live one."""
    if not backup_file.is_file():
        raise BackupError("The backup file was not found")
    identity = _check_identity_file(identity)
    scratch = f"moneytrack_verify_{secrets.token_hex(4)}"
    decrypt = [_tool("age"), "--decrypt", "--identity", str(identity), str(backup_file)]
    drop = f"DROP DATABASE IF EXISTS `{scratch}`"
    _query(
        cfg,
        f"CREATE DATABASE `{scratch}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci",
        docker_service,
    )
    try:
        _run_pipeline(
            decrypt,
            client_command(cfg, scratch, docker_service),
            process_env(cfg),
            second_stdout=subprocess.DEVNULL,
        )
        restored = table_counts(cfg, scratch, docker_service)
        live = table_counts(cfg, cfg.name, docker_service)
    finally:
        _query(cfg, drop, docker_service)
    differences = compare_counts(restored, live)
    return VerifyResult(
        ok=not differences or allow_drift,
        drift=bool(differences),
        restored=restored.tables,
        live=live.tables,
        differences=differences,
    )
