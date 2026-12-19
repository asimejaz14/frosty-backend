-- Volume seed for latency checks: ~62 days x 160 orders, 3 lines each.
SELECT setseed(0.42);

INSERT INTO customers (id, name, created_at)
SELECT 'cus_b' || g, 'Customer ' || g, now() - interval '70 days'
FROM generate_series(1, 3000) g;

INSERT INTO orders (id, customer_id, customer_name, table_number, status, payment_status,
                    business_date, created_at, updated_at, completed_at, cancelled_at, created_by)
SELECT 'ord_b' || g,
       CASE WHEN g % 3 <> 0 THEN 'cus_b' || (1 + (g * 7919) % 3000) END,
       CASE WHEN g % 3 <> 0 THEN 'Customer ' || (1 + (g * 7919) % 3000) END,
       CASE WHEN g % 3 = 0 OR g % 5 = 0 THEN (1 + g % 30)::text END,
       CASE WHEN g % 20 = 0 THEN 'cancelled' WHEN g <= 40 THEN 'running' ELSE 'completed' END,
       CASE WHEN g % 20 <> 0 AND g > 40 THEN 'paid' ELSE 'unpaid' END,
       bdate(ts), ts, ts,
       CASE WHEN g % 20 <> 0 AND g > 40 THEN ts + interval '50 minutes' END,
       CASE WHEN g % 20 = 0 THEN ts + interval '10 minutes' END,
       'stf_bench'
FROM (SELECT g, now() - (g * interval '33 seconds') - (random() * interval '20 seconds') AS ts
      FROM generate_series(1, 10000) g) s;

WITH m AS (SELECT id, category_id, name, base_price, row_number() OVER (ORDER BY id) - 1 AS rn,
                  count(*) OVER () AS cnt FROM menu_items WHERE category_id <> 'shisha')
INSERT INTO order_items (id, order_id, kind, category, menu_item_id, name, base_price, unit_price, quantity, added_at)
SELECT 'li_b' || o.n || '_' || k, o.id, 'menu', m.category_id, m.id, m.name, m.base_price,
       CASE WHEN (o.n + k) % 17 = 0 THEN m.base_price - 100 ELSE m.base_price END,
       1 + (o.n + k) % 3, o.created_at
FROM (SELECT id, created_at, substr(id, 6)::int AS n FROM orders) o
CROSS JOIN generate_series(1, 2) k
JOIN m ON m.rn = (o.n * 31 + k * 7) % m.cnt;

WITH f AS (SELECT id, name, base_price, row_number() OVER (ORDER BY id) - 1 AS rn, count(*) OVER () AS cnt
           FROM menu_items WHERE category_id = 'shisha')
INSERT INTO order_items (id, order_id, kind, category, name, base_price, unit_price, quantity, combo_key, flavors, added_at)
SELECT 'li_s' || o.n, o.id, 'shisha', 'shisha',
       CASE WHEN a.name < b.name THEN a.name || ' + ' || b.name ELSE b.name || ' + ' || a.name END,
       greatest(a.base_price, b.base_price), greatest(a.base_price, b.base_price), 1,
       CASE WHEN a.id < b.id THEN a.id || '+' || b.id ELSE b.id || '+' || a.id END,
       jsonb_build_array(jsonb_build_object('id', 'fs_a' || o.n, 'flavorId', a.id, 'flavorName', a.name),
                         jsonb_build_object('id', 'fs_b' || o.n, 'flavorId', b.id, 'flavorName', b.name)),
       o.created_at
FROM (SELECT id, created_at, substr(id, 6)::int AS n FROM orders) o
JOIN f a ON a.rn = (o.n * 13) % a.cnt
JOIN f b ON b.rn = (o.n * 13 + 1 + o.n % 5) % b.cnt
WHERE o.n % 2 = 0;

UPDATE orders o SET subtotal = s.t, total = s.t
FROM (SELECT order_id, sum(line_total)::int t FROM order_items GROUP BY 1) s WHERE s.order_id = o.id;

INSERT INTO payments (id, order_id, amount, amount_received, method, paid_at, actor_id)
SELECT 'pay_' || id, id, total, total, CASE WHEN number % 3 = 0 THEN 'online' ELSE 'cash' END, completed_at, 'stf_bench'
FROM orders WHERE status = 'completed';

UPDATE customers c SET visits = s.n, last_visit_at = s.last
FROM (SELECT customer_id, count(*) n, max(completed_at) last FROM orders
      WHERE status = 'completed' AND customer_id IS NOT NULL GROUP BY 1) s
WHERE s.customer_id = c.id;

INSERT INTO audit_events (type, entity, entity_id, entity_label, actor_id, actor_name, at, next)
SELECT 'item.added', 'order', o.id, '#' || o.number, 'stf_bench', 'Bench User', i.added_at, i.quantity || ' × ' || i.name
FROM order_items i JOIN orders o ON o.id = i.order_id;

ANALYZE;
