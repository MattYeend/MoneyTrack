-- Create the user interactively first (see CLI commands), then run this file.
-- No DDL rights and no GRANT ALL. Cascading deletes need no child-table DELETE.
-- The Docker init script rewrites 'localhost' to '%' for container networking.
GRANT SELECT, INSERT         ON moneytrack.accounts       TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT         ON moneytrack.categories     TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT, DELETE ON moneytrack.category_rules TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT, UPDATE ON moneytrack.transactions   TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE ON moneytrack.products TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT         ON moneytrack.price_history  TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT         ON moneytrack.audit_log      TO 'moneytrack_app'@'localhost';
GRANT SELECT, UPDATE         ON moneytrack.audit_chain_head TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT, UPDATE ON moneytrack.users        TO 'moneytrack_app'@'localhost';
GRANT SELECT, INSERT, UPDATE ON moneytrack.budgets      TO 'moneytrack_app'@'localhost';
FLUSH PRIVILEGES;