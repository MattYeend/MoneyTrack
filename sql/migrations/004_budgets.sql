-- Migration 004: monthly budget per category, in integer pence.
CREATE TABLE IF NOT EXISTS budgets (
    id            INT UNSIGNED    NOT NULL AUTO_INCREMENT,
    category_id   INT UNSIGNED    NOT NULL,
    monthly_pence BIGINT UNSIGNED NOT NULL,
    updated_at    TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP
                                  ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_budgets_category (category_id),
    CONSTRAINT chk_budgets_amount CHECK (monthly_pence > 0),
    CONSTRAINT fk_budgets_category FOREIGN KEY (category_id)
        REFERENCES categories (id) ON DELETE CASCADE
) ENGINE = InnoDB;