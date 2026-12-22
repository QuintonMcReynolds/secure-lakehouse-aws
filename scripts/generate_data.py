"""Creates three days of synthetic source data, including deliberate mistakes.

All of it is made up: no real units, equipment or records.
"""

import argparse
import csv
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

UNITS = ["alpha", "bravo", "charlie", "delta"]
CATEGORIES = ["vehicle", "generator", "radio", "aircraft"]
START = datetime(2026, 1, 5)


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def generate(root: Path, equipment: int = 200, orders: int = 600, seed: int = 7) -> None:
    rng = random.Random(seed)
    seq = 0
    live: dict[str, dict] = {}

    def event(op: str, row: dict) -> dict:
        nonlocal seq
        seq += 1
        return {"op": op, "seq": seq, **row}

    for day in range(3):
        now = START + timedelta(days=day)
        folder = root / "landing" / now.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)

        with open(folder / "equipment.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["equipment_id", "unit", "category", "in_service_date", "updated_at"])
            for i in range(equipment + day * 5):
                w.writerow([f"EQ{i:04}", UNITS[i % 4], CATEGORIES[i % 3], "2020-03-01", iso(now)])

        parts = [
            {
                "id": f"P{i:03}",
                "description": f"Part {i}",
                "stock": {"on_hand": rng.randint(0, 30), "reorder_point": 10},
                "updated_at": iso(now),
            }
            for i in (range(40) if day == 0 else rng.sample(range(40), 12))
        ]
        if day == 1:
            parts[0]["stock"]["on_hand"] = -4  # impossible stock level
        (folder / "parts.json").write_text(json.dumps({"page": 1, "items": parts}, indent=1))

        events = []
        for _ in range(orders if day == 0 else orders // 10):
            opened = now + timedelta(minutes=rng.randint(0, 600))
            row = {
                "work_order_id": f"WO{seq:06}",
                "equipment_id": f"EQ{rng.randrange(equipment):04}",
                "part_id": f"P{rng.randrange(40):03}",
                "status": rng.choice(["open", "waiting_parts"]),
                "priority": rng.choices([1, 2, 3, 4, 5], [1, 2, 6, 8, 8])[0],
                "opened_at": iso(opened),
                "closed_at": None,
            }
            live[row["work_order_id"]] = row
            events.append(event("I", row))
        for wid in rng.sample(sorted(live), int(len(live) * 0.55)):
            row = live[wid]
            hours = rng.randint(2, 40)
            closed = datetime.strptime(row["opened_at"], "%Y-%m-%dT%H:%M:%SZ")
            row = {**row, "status": "closed", "closed_at": iso(closed + timedelta(hours=hours))}
            live[wid] = row
            events.append(event("U", row))
        for wid in rng.sample(sorted(live), 8):
            events.append(event("D", live.pop(wid)))

        if day == 2:
            events += events[:10]  # the feed delivers some events twice
            events.append({**event("I", next(iter(live.values()))), "priority": "urgent"})
            events.append({**event("I", next(iter(live.values()))), "status": "lost"})
        rng.shuffle(events)  # and out of order
        lines = [json.dumps(e) for e in events]
        if day == 2:
            lines.append('{"op": "I", "seq": ')  # truncated line
        (folder / "work_orders.jsonl").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/lake"))
    args = parser.parse_args()
    generate(args.root)
    print(f"Wrote 3 daily batches to {args.root}/landing")
