import pytest

from moneytrack import backup
from moneytrack.errors import BackupError

UNSAFE = ["a'b", "a`b", "a b", "a\n", "", "x" * 65, "a;DROP TABLE t", "a-b"]


def test_tables_sql_exact_output() -> None:
    assert backup._tables_sql("moneytrack") == (
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'moneytrack' AND table_type = 'BASE TABLE' "
        "ORDER BY table_name"
    )


def test_count_sql_exact_output() -> None:
    assert backup._count_sql("moneytrack", "users") == (
        "SELECT COUNT(*) FROM `moneytrack`.`users`"
    )


def test_triggers_sql_exact_output() -> None:
    assert backup._triggers_sql("moneytrack") == (
        "SELECT COUNT(*) FROM information_schema.triggers "
        "WHERE trigger_schema = 'moneytrack'"
    )


@pytest.mark.parametrize("value", UNSAFE)
def test_identifier_rejects_unsafe_values(value: str) -> None:
    with pytest.raises(BackupError):
        backup._identifier(value)


@pytest.mark.parametrize("value", UNSAFE)
def test_sql_builders_reject_unsafe_database(value: str) -> None:
    with pytest.raises(BackupError):
        backup._tables_sql(value)
    with pytest.raises(BackupError):
        backup._count_sql(value, "users")
    with pytest.raises(BackupError):
        backup._triggers_sql(value)


@pytest.mark.parametrize("value", UNSAFE)
def test_count_sql_rejects_unsafe_table(value: str) -> None:
    with pytest.raises(BackupError):
        backup._count_sql("moneytrack", value)


@pytest.mark.parametrize("value", ["moneytrack", "db_1", "A" * 64])
def test_identifier_accepts_safe_values(value: str) -> None:
    assert backup._identifier(value) == value
