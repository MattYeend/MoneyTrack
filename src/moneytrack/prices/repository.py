"""Parameterised data access for the price tracker."""

from __future__ import annotations

from typing import Any

from mysql.connector.abstracts import MySQLCursorAbstract

Row = dict[str, Any]


def insert_product(
    cursor: MySQLCursorAbstract,
    name: str,
    url: str,
    url_hash: str,
    source_type: str,
    selector: str | None,
    json_pointer: str | None,
    target_price_pence: int | None,
) -> int:
    cursor.execute(
        "INSERT INTO products (name, url, url_hash, source_type, css_selector, "
        "json_pointer, target_price_pence) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (name, url, url_hash, source_type, selector, json_pointer, target_price_pence),
    )
    return int(cursor.lastrowid)


def get_product(cursor: MySQLCursorAbstract, name: str) -> Row | None:
    cursor.execute(
        "SELECT id, name, url, source_type, css_selector, json_pointer, "
        "target_price_pence, last_alert_pence, active "
        "FROM products WHERE name = %s",
        (name,),
    )
    return cursor.fetchone()


def list_products(cursor: MySQLCursorAbstract, active_only: bool) -> list[Row]:
    cursor.execute(
        "SELECT id, name, url, source_type, css_selector, json_pointer, "
        "target_price_pence, last_alert_pence, active "
        "FROM products WHERE active >= %s ORDER BY name",
        (1 if active_only else 0,),
    )
    return cursor.fetchall()


def delete_product(cursor: MySQLCursorAbstract, name: str) -> int:
    cursor.execute("DELETE FROM products WHERE name = %s", (name,))
    return int(cursor.rowcount)


def latest_price(cursor: MySQLCursorAbstract, product_id: int) -> int | None:
    cursor.execute(
        "SELECT price_pence FROM price_history WHERE product_id = %s "
        "ORDER BY checked_at DESC, id DESC LIMIT 1",
        (product_id,),
    )
    row = cursor.fetchone()
    return int(row["price_pence"]) if row else None


def insert_price(
    cursor: MySQLCursorAbstract, product_id: int, price_pence: int
) -> None:
    cursor.execute(
        "INSERT INTO price_history (product_id, price_pence) VALUES (%s, %s)",
        (product_id, price_pence),
    )


def price_history(
    cursor: MySQLCursorAbstract, product_id: int, limit: int
) -> list[Row]:
    cursor.execute(
        "SELECT price_pence, checked_at FROM price_history "
        "WHERE product_id = %s ORDER BY checked_at DESC, id DESC LIMIT %s",
        (product_id, limit),
    )
    return cursor.fetchall()


def watchlist(cursor: MySQLCursorAbstract) -> list[Row]:
    cursor.execute(
        "SELECT p.name, p.target_price_pence, "
        "(SELECT ph.price_pence FROM price_history ph WHERE ph.product_id = p.id "
        " ORDER BY ph.checked_at DESC, ph.id DESC LIMIT 1) AS latest_pence, "
        "(SELECT MIN(ph.price_pence) FROM price_history ph "
        " WHERE ph.product_id = p.id) AS lowest_pence "
        "FROM products p WHERE p.active = 1 ORDER BY p.name"
    )
    return cursor.fetchall()


def set_last_alert(
    cursor: MySQLCursorAbstract, product_id: int, price_pence: int | None
) -> None:
    cursor.execute(
        "UPDATE products SET last_alert_pence = %s WHERE id = %s",
        (price_pence, product_id),
    )


def update_url(
    cursor: MySQLCursorAbstract, product_id: int, url: str, url_hash: str
) -> None:
    cursor.execute(
        "UPDATE products SET url = %s, url_hash = %s, last_alert_pence = NULL "
        "WHERE id = %s",
        (url, url_hash, product_id),
    )
