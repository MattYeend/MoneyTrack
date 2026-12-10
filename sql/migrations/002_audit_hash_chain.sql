-- Each new audit row stores the hash of the previous row (prev_hash) and its own
-- hash (row_hash). Rows written before this migration keep NULL hashes and are
-- reported as "legacy" by `moneytrack audit verify`.
ALTER TABLE audit_log
    ADD COLUMN prev_hash CHAR(64) NULL AFTER detail,
    ADD COLUMN row_hash  CHAR(64) NULL AFTER prev_hash,
    ADD UNIQUE KEY uq_audit_row_hash (row_hash);

-- Single-row table that serialises writers, so concurrent writers cannot fork the
-- chain, and records the newest hash so removal of the newest rows is detectable.
CREATE TABLE IF NOT EXISTS audit_chain_head (
    id        TINYINT UNSIGNED NOT NULL,
    last_hash CHAR(64)         NOT NULL,
    last_id   BIGINT UNSIGNED  NOT NULL DEFAULT 0,
    PRIMARY KEY (id),
    CONSTRAINT chk_audit_chain_head_id CHECK (id = 1)
) ENGINE = InnoDB;

INSERT IGNORE INTO audit_chain_head (id, last_hash, last_id)
VALUES (1, REPEAT('0', 64), 0);