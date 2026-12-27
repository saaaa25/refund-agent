-- Runs once, when the database volume is first created.
-- Each service gets its own role and schema and cannot read the other's.
\getenv app_password APP_DB_PASSWORD
\getenv payments_password PAYMENTS_DB_PASSWORD

CREATE ROLE app LOGIN PASSWORD :'app_password';
CREATE ROLE payments LOGIN PASSWORD :'payments_password';

CREATE SCHEMA app AUTHORIZATION app;
CREATE SCHEMA payments AUTHORIZATION payments;

-- The tests create and drop their own schemas in a separate database.
CREATE DATABASE refund_test;
GRANT CREATE ON DATABASE refund_test TO app, payments;
