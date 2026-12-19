-- A running order with no items can be discarded: it was never really
-- started, so it leaves history and every report. The row is kept (soft
-- delete) so its audit trail still points somewhere; every read filters on
-- discarded_at IS NULL. Its number is not reused.
ALTER TABLE orders ADD COLUMN discarded_at timestamptz;

DROP INDEX orders_running;
CREATE INDEX orders_running ON orders (created_at) WHERE status = 'running' AND discarded_at IS NULL;
