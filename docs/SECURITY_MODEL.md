# Authentication and access control: threat model

Covers sign-in, roles and user management (issue #14).

## What is protected

| Asset | Why it matters |
|---|---|
| Financial data (transactions, budgets) | Private and sensitive |
| User password hashes | Would allow offline guessing if stolen |
| The audit log | Evidence of who did what |
| Price-check and email credentials | Abuse of outbound access |

## Roles

| Role | Can do |
|---|---|
| viewer | Reports, listings, exports |
| editor | Everything a viewer can, plus imports, rules, budgets, products and price checks |
| admin | Everything an editor can, plus user management, `audit verify` and `audit export` |

Every service function checks the role before doing any work. Checks live in the service layer, not only in the command line, so any future front end gets them too.

## Threats and controls

| Threat | Control | Residual risk |
|---|---|---|
| Guessing a password | argon2id hashing (slow and memory-hard); 12 to 128 character passwords; five failures lock the account for 15 minutes | Lockout can be used to annoy a known user. An admin can reset it with `user set-password` |
| Learning which user names exist | One generic failure message for unknown user, wrong password, locked and inactive accounts; a dummy hash is checked for unknown users so timing is similar | Account creation errors (duplicate user name) are only available to admins |
| Stealing the database | Only salted argon2id hashes are stored | Weak passwords can still be guessed offline; the length rule helps |
| Password exposed on a command line | Passwords are never accepted as arguments; use a prompt or `--password-env` | An environment variable is visible to the same operating system user and root |
| Using a viewer account to change data | Role checks in every service function; tested for each write operation | A bug in a future function that forgets `require()`. Tests cover all current functions |
| Rewriting history after a break-in | Audit rows are hash-chained and sign-in outcomes are audited | An attacker with full database control can rewrite both; ship the log off the server (see `AUDIT_LOG.md`) |
| The application database user adding an admin | Not prevented: that user can insert into `users` | Keep the application database credentials secret and use `audit verify` plus the shipped log to spot unexpected `USER_ADD` rows |
| Flooding the log with fake sign-ins | Attempts for unknown users are audited without counting against a user | Per-address rate limiting belongs in front of any network API (issue #25) |
| Weak first account | `admin bootstrap` uses the administrative database credentials, only works while no user exists, and applies the same password rules | The administrative credentials must be protected |

## ISO 27001:2022 control mapping

| Control | How it is met |
|---|---|
| 5.15 Access control | Three roles, least privilege by default, enforced in code |
| 5.16 Identity management | Named users only, no shared account, deactivation instead of deletion, last admin protected |
| 5.17 Authentication information | argon2id hashes, length limits, reset by an admin clears locks, passwords never logged |
| 8.2 Privileged access rights | Admin role separate from editor; migrations and bootstrap use a different database account |
| 8.5 Secure authentication | Lockout, generic errors, timing equalisation, audited outcomes |
| 8.15 Logging | `LOGIN_SUCCESS`, `LOGIN_FAILED`, `LOGIN_BLOCKED`, `USER_LOCKED`, `USER_ADD`, `USER_DEACTIVATE`, `PASSWORD_SET`, `USER_BOOTSTRAP` in the hash-chained audit log |

## Not covered yet

- Multi-factor authentication.
- Password expiry and a history of old passwords.
- Single sign-on or an external identity provider.
- Per-address throttling (needed once there is a network API).
