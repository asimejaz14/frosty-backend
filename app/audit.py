"""Audit events are collected during a request and written in one statement,
inside the same transaction as the change they describe."""

from dataclasses import dataclass, field

import asyncpg

from .deps import Actor


@dataclass(slots=True)
class Event:
    type: str
    entity: str
    entity_id: str
    entity_label: str
    prev: str | None = None
    next: str | None = None
    details: str | None = None


@dataclass(slots=True)
class AuditBatch:
    actor_id: str
    actor_name: str
    events: list[Event] = field(default_factory=list)

    @classmethod
    def of(cls, actor: Actor) -> "AuditBatch":
        return cls(actor.id, actor.name)

    def add(
        self,
        type: str,
        entity: str,
        entity_id: str,
        entity_label: str,
        prev: str | None = None,
        next: str | None = None,
        details: str | None = None,
    ) -> None:
        self.events.append(Event(type, entity, entity_id, entity_label, prev, next, details or None))

    def order(self, type: str, order_id: str, number: int, **kw) -> None:
        self.add(type, "order", order_id, f"#{number}", **kw)

    def _insert_sql(self, args: list) -> str:
        """INSERT statement for the pending events; appends its parameters to `args`."""
        ev = self.events
        start = len(args) + 1
        args.extend(
            [
                self.actor_id,
                self.actor_name,
                [e.type for e in ev],
                [e.entity for e in ev],
                [e.entity_id for e in ev],
                [e.entity_label for e in ev],
                [e.prev for e in ev],
                [e.next for e in ev],
                [e.details for e in ev],
            ]
        )
        p = [f"${i}" for i in range(start, start + 9)]
        return f"""
            INSERT INTO audit_events (type, entity, entity_id, entity_label, actor_id, actor_name, prev, next, details)
            SELECT t, e, eid, lbl, {p[0]}, {p[1]}, pv, nx, d
            FROM unnest({p[2]}::text[], {p[3]}::text[], {p[4]}::text[], {p[5]}::text[],
                        {p[6]}::text[], {p[7]}::text[], {p[8]}::text[])
                 WITH ORDINALITY AS x(t, e, eid, lbl, pv, nx, d, ord)
            ORDER BY ord"""

    def cte(self, args: list) -> str:
        """`WITH` item that writes the pending events as part of a larger
        statement (saves a round trip). Empty string when there is nothing to write."""
        if not self.events:
            return ""
        sql = f"audit_ins AS ({self._insert_sql(args)})"
        self.events = []
        return sql

    async def flush(self, conn: asyncpg.Connection) -> None:
        if not self.events:
            return
        args: list = []
        sql = self._insert_sql(args)
        await conn.execute(sql, *args)
        self.events = []
