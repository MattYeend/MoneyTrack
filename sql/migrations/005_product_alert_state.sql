-- Migration 005: remember the price we last alerted about, so an unchanged price
-- never produces a second email.
ALTER TABLE products
    ADD COLUMN last_alert_pence INT UNSIGNED NULL AFTER target_price_pence;