"""SQL fragments that build API JSON (camelCase keys, ISO UTC timestamps)
directly in Postgres, so responses skip Python serialisation entirely.

Optional fields come back as null rather than being stripped: the contract
allows either, and stripping makes Postgres re-parse every document.
Each fragment expects the table alias named in its comment.
"""

# alias s
STAFF = """json_build_object(
    'id', s.id, 'name', s.name, 'initials', s.initials, 'username', s.username,
    'active', s.active, 'createdAt', iso(s.created_at), 'lastSignInAt', iso(s.last_sign_in_at))"""

# alias st
SETTINGS = """json_build_object(
    'businessName', st.business_name, 'timezone', st.timezone,
    'dayStartHour', st.day_start_hour, 'currency', st.currency, 'tableAreas', st.table_areas)"""

# alias m. A shisha flavor's basePrice is its type's current price (derived,
# never stored per flavor).
MENU_ITEM = """json_build_object(
    'id', m.id, 'categoryId', m.category_id, 'name', m.name, 'description', m.description,
    'basePrice', coalesce((SELECT t.price FROM shisha_tiers t WHERE t.id = m.shisha_tier), m.base_price),
    'shishaTier', m.shisha_tier, 'section', m.section, 'available', m.available, 'imageUrl', m.image_url,
    'createdAt', iso(m.created_at), 'updatedAt', iso(m.updated_at))"""

# alias t
SHISHA_TIER = """json_build_object(
    'id', t.id, 'name', t.name, 'price', t.price, 'updatedAt', iso(t.updated_at))"""

# alias c
CUSTOMER = """json_build_object(
    'id', c.id, 'name', c.name, 'createdAt', iso(c.created_at), 'updatedAt', iso(c.updated_at),
    'visits', c.visits, 'lastVisitAt', iso(c.last_visit_at))"""

# alias e
AUDIT_EVENT = """json_build_object(
    'id', 'evt_' || e.id, 'type', e.type, 'entity', e.entity, 'entityId', e.entity_id,
    'entityLabel', e.entity_label, 'actorId', e.actor_id, 'actorName', e.actor_name,
    'at', iso(e.at), 'prev', e.prev, 'next', e.next, 'details', e.details)"""

# alias o (a row of `orders`). Inlined rather than a SQL function: Postgres
# cannot inline a function taking a whole row, and calling one per order
# doubles the cost of large lists.
ORDER = """json_build_object(
    'id', o.id,
    'number', o.number,
    'customerId', o.customer_id,
    'customerName', o.customer_name,
    'tableNumber', o.table_number,
    'status', o.status,
    'paymentStatus', o.payment_status,
    'businessDate', o.business_date,
    'items', coalesce((
        SELECT json_agg(json_build_object(
            'id', i.id, 'orderId', i.order_id, 'kind', i.kind, 'category', i.category,
            'menuItemId', i.menu_item_id, 'name', i.name, 'basePrice', i.base_price,
            'unitPrice', i.unit_price, 'quantity', i.quantity, 'lineTotal', i.line_total,
            'notes', i.notes, 'flavors', i.flavors, 'comboKey', i.combo_key, 'shishaTier', i.shisha_tier,
            'addedAt', iso(i.added_at)) ORDER BY i.added_at, i.id)
        FROM order_items i WHERE i.order_id = o.id AND i.removed_at IS NULL
    ), '[]'::json),
    'payments', coalesce((
        SELECT json_agg(json_build_object(
            'id', p.id, 'orderId', p.order_id, 'amount', p.amount,
            'amountReceived', p.amount_received, 'method', p.method, 'status', p.status,
            'paidAt', iso(p.paid_at), 'actorId', p.actor_id))
        FROM payments p WHERE p.order_id = o.id
    ), '[]'::json),
    'subtotal', o.subtotal,
    'serviceCharge', o.service_charge,
    'serviceChargeEdited', o.service_charge_edited,
    'total', o.total,
    'createdAt', iso(o.created_at),
    'updatedAt', iso(o.updated_at),
    'completedAt', iso(o.completed_at),
    'cancelledAt', iso(o.cancelled_at),
    'cancellationReason', o.cancellation_reason,
    'createdBy', o.created_by)"""


def array(expr: str) -> str:
    """Wrap a per-row JSON expression into an aggregate that yields '[]' when empty."""
    return f"coalesce(json_agg({expr}), '[]'::json)"
