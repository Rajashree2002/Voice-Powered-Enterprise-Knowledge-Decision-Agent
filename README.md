# Enterprise Knowledge Copilot PostgreSQL demo snapshot

`database.dump` is a PostgreSQL 16 custom-format archive. It contains the database schema and demo data for the Plant repository, document chunks, tickets, users, file grants, maintenance tasks, and approvals. The archive was verified by restoring it to a new PostgreSQL database.

Restore it into an empty database using PostgreSQL 16 client tools.

```sh
createdb enterprise_copilot_demo
pg_restore --exit-on-error --single-transaction --no-owner --no-acl --dbname=enterprise_copilot_demo database.dump
```

Set new login credentials for any demo accounts you want to use. The snapshot omits passwords, SSO identities, personal activity, and local file paths. Original files and Qdrant indexes are managed separately from PostgreSQL and need to be loaded separately for full document retrieval.
