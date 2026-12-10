-- Migration 001: initial schema. The migration runner creates and selects the database.

CREATE TABLE IF NOT EXISTS accounts (
    id         INT UNSIGNED NOT NULL AUTO_INCREMENT,
    name       VARCHAR(100) NOT NULL,
    currency   CHAR(3)      NOT NULL DEFAULT 'GBP',
    created_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_accounts_name (name)
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS categories (
    id         INT UNSIGNED NOT NULL AUTO_INCREMENT,
    name       VARCHAR(100) NOT NULL,
    created_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_categories_name (name)
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS category_rules (
    id          INT UNSIGNED NOT NULL AUTO_INCREMENT,
    category_id INT UNSIGNED NOT NULL,
    pattern     VARCHAR(100) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_rules_pattern (pattern),
    CONSTRAINT fk_rules_category FOREIGN KEY (category_id)
        REFERENCES categories (id) ON DELETE CASCADE
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS transactions (
    id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    account_id   INT UNSIGNED    NOT NULL,
    category_id  INT UNSIGNED    NULL,
    booked_on    DATE            NOT NULL,
    description  VARCHAR(255)    NOT NULL,
    amount_pence BIGINT          NOT NULL,
    dedupe_hash  CHAR(64)        NOT NULL,
    created_at   TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_transactions_hash (dedupe_hash),
    KEY idx_transactions_booked (booked_on),
    KEY idx_transactions_account_booked (account_id, booked_on),
    CONSTRAINT chk_transactions_amount CHECK (amount_pence <> 0),
    CONSTRAINT fk_transactions_account FOREIGN KEY (account_id)
        REFERENCES accounts (id) ON DELETE RESTRICT,
    CONSTRAINT fk_transactions_category FOREIGN KEY (category_id)
        REFERENCES categories (id) ON DELETE SET NULL
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS products (
    id                 INT UNSIGNED  NOT NULL AUTO_INCREMENT,
    name               VARCHAR(100)  NOT NULL,
    url                VARCHAR(2048) NOT NULL,
    url_hash           CHAR(64)      NOT NULL,
    css_selector       VARCHAR(255)  NOT NULL,
    target_price_pence INT UNSIGNED  NULL,
    active             TINYINT(1)    NOT NULL DEFAULT 1,
    created_at         TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_products_name (name),
    UNIQUE KEY uq_products_url_hash (url_hash)
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS price_history (
    id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    product_id  INT UNSIGNED    NOT NULL,
    price_pence INT UNSIGNED    NOT NULL,
    checked_at  TIMESTAMP(6)    NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    KEY idx_price_product_checked (product_id, checked_at),
    CONSTRAINT fk_price_product FOREIGN KEY (product_id)
        REFERENCES products (id) ON DELETE CASCADE
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    actor       VARCHAR(64)     NOT NULL,
    action      VARCHAR(40)     NOT NULL,
    detail      JSON            NOT NULL,
    occurred_at TIMESTAMP(6)    NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (id),
    KEY idx_audit_actor (actor, occurred_at),
    KEY idx_audit_action (action, occurred_at)
) ENGINE = InnoDB;

DELIMITER $$

DROP TRIGGER IF EXISTS trg_audit_log_block_update$$

CREATE TRIGGER trg_audit_log_block_update
BEFORE UPDATE ON audit_log FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit_log is immutable';
END$$

DROP TRIGGER IF EXISTS trg_audit_log_block_delete$$

CREATE TRIGGER trg_audit_log_block_delete
BEFORE DELETE ON audit_log FOR EACH ROW
BEGIN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit_log is immutable';
END$$

DELIMITER ;