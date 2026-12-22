"""Analytics tables, written in Spark SQL."""

READINESS = """
WITH open_orders AS (
    SELECT equipment_id, count(*) AS open_orders, min(priority) AS top_priority
    FROM work_orders WHERE status <> 'closed' GROUP BY equipment_id
),
repairs AS (
    SELECT e.unit,
           avg((unix_timestamp(w.closed_at) - unix_timestamp(w.opened_at)) / 3600.0) AS avg_hours
    FROM work_orders w JOIN equipment e USING (equipment_id)
    WHERE w.status = 'closed' GROUP BY e.unit
)
SELECT e.unit,
       count(*)                                                      AS equipment_count,
       coalesce(sum(o.open_orders), 0)                               AS open_orders,
       -- An open priority 1 or 2 order takes the equipment out of service.
       count_if(o.top_priority <= 2)                                 AS equipment_down,
       round(100.0 * (1 - count_if(o.top_priority <= 2) / count(*)), 1) AS readiness_pct,
       round(max(r.avg_hours), 1)                                    AS avg_repair_hours
FROM equipment e
LEFT JOIN open_orders o USING (equipment_id)
LEFT JOIN repairs r ON r.unit = e.unit
GROUP BY e.unit
"""

PARTS_SHORTAGES = """
SELECT p.part_id, p.description, p.on_hand, p.reorder_point,
       count(w.work_order_id) AS orders_waiting,
       min(w.priority)        AS top_priority
FROM parts p
JOIN work_orders w ON w.part_id = p.part_id AND w.status = 'waiting_parts'
WHERE p.on_hand <= p.reorder_point
GROUP BY p.part_id, p.description, p.on_hand, p.reorder_point
"""

GOLD_TABLES = {"readiness_by_unit": READINESS, "parts_shortages": PARTS_SHORTAGES}

ORPHAN_ORDERS = """
SELECT count(*) AS n FROM work_orders w LEFT ANTI JOIN equipment e USING (equipment_id)
"""
