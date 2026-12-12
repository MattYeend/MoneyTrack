-- Migration 006: products can read their price from an HTML page (CSS selector) or
-- from a JSON API endpoint (JSON pointer).
ALTER TABLE products
    ADD COLUMN source_type ENUM('html', 'json') NOT NULL DEFAULT 'html' AFTER url_hash,
    ADD COLUMN json_pointer VARCHAR(255) NULL AFTER css_selector,
    MODIFY COLUMN css_selector VARCHAR(255) NULL,
    ADD CONSTRAINT chk_products_source CHECK (
        (source_type = 'html' AND css_selector IS NOT NULL AND json_pointer IS NULL)
        OR (source_type = 'json' AND json_pointer IS NOT NULL AND css_selector IS NULL)
    );
