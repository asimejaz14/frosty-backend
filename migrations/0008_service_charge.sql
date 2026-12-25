-- Service charge on orders. It follows the subtotal (items only) until staff
-- set an amount on a running order; total = subtotal + service_charge.

-- The usual charge for a bill. The only place the amounts are defined.
CREATE FUNCTION usual_service_charge(subtotal integer) RETURNS integer
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$
    SELECT CASE WHEN subtotal <= 0 THEN 0
                WHEN subtotal < 5000 THEN 100
                WHEN subtotal < 10000 THEN 200
                ELSE 300 END
$$;

ALTER TABLE orders
    ADD COLUMN service_charge integer NOT NULL DEFAULT 0 CHECK (service_charge >= 0),
    ADD COLUMN service_charge_edited boolean NOT NULL DEFAULT false;

-- Completed and cancelled orders keep a charge of 0 and the total they were
-- billed. Running orders get the usual charge.
UPDATE orders
SET service_charge = usual_service_charge(subtotal), total = subtotal + usual_service_charge(subtotal)
WHERE status = 'running' AND discarded_at IS NULL;
