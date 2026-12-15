# Security Policy

## Supported versions

Watchtower is developed on `main` and released from it. Reports against the latest release or against `main` get fixed; older commits do not.

| Version | Supported |
| :-- | :-- |
| `main` and the latest release | yes |
| anything older | no |

## Report a vulnerability

Use GitHub's private vulnerability reporting: **Security**, then **Report a vulnerability**, or open <https://github.com/josmerod/watchtower/security/advisories/new>. Do not open a public issue.

Include what you can: the affected part (an ETL, the dashboard, the API, the deployment), how to reproduce it, its impact, and the release or commit where you saw it.

This is a personal project maintained in spare time, so the answer may take days rather than hours.

## Scope

-   Test against your own instance, never against the public one. A report verified on your machine is enough.
-   Do not run automated scanners against the public instance.
