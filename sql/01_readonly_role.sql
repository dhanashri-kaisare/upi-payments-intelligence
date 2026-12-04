-- PostgreSQL only. Run ONCE as the database owner (Neon: SQL editor). Then set
-- READONLY_DATABASE_URL to this role's connection string; leave DATABASE_URL for the ETL.
-- Replace the password. The role can read the three analytics tables and nothing else:
-- it cannot see etl_audit / etl_rejects / backups, and cannot write or create anything.

CREATE ROLE upi_readonly LOGIN PASSWORD 'CHANGE_ME';
REVOKE ALL ON SCHEMA public FROM upi_readonly;
GRANT USAGE ON SCHEMA public TO upi_readonly;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT SELECT ON upi_monthly, dim_month, upi_remitter_banks TO upi_readonly;
ALTER ROLE upi_readonly SET default_transaction_read_only = on;
ALTER ROLE upi_readonly SET statement_timeout = '3000ms';

-- Role already exists from Step 1? Run only this line:
-- GRANT SELECT ON upi_remitter_banks TO upi_readonly;
