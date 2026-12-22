"""Data contracts: the columns, types and rules each source must satisfy.

Every value is read as text first and cast here, so a bad value is caught and quarantined with a
reason instead of silently turning into NULL.
"""

from dataclasses import dataclass, field

from pyspark.sql import DataFrame
from pyspark.sql import functions as F


class SchemaError(Exception):
    """The batch is missing a required column, so none of it can be trusted."""


@dataclass(frozen=True)
class Contract:
    name: str
    key: str
    order_by: str  # the newest value of this column wins when a key appears twice
    columns: dict[str, str]  # column -> Spark SQL type
    required: tuple[str, ...]
    rules: dict[str, str] = field(default_factory=dict)  # rule name -> SQL that must be true
    skip_rules_when: str = "false"  # e.g. CDC deletes only need a key and a sequence number


EQUIPMENT = Contract(
    name="equipment",
    key="equipment_id",
    order_by="updated_at",
    columns={
        "equipment_id": "string",
        "unit": "string",
        "category": "string",
        "in_service_date": "date",
        "updated_at": "timestamp",
    },
    required=("equipment_id", "unit", "updated_at"),
    rules={"known_category": "category in ('vehicle', 'generator', 'radio', 'aircraft')"},
)

PARTS = Contract(
    name="parts",
    key="part_id",
    order_by="updated_at",
    columns={
        "part_id": "string",
        "description": "string",
        "on_hand": "int",
        "reorder_point": "int",
        "updated_at": "timestamp",
    },
    required=("part_id", "on_hand", "reorder_point", "updated_at"),
    rules={"stock_not_negative": "on_hand >= 0"},
)

WORK_ORDERS = Contract(
    name="work_orders",
    key="work_order_id",
    order_by="seq",
    columns={
        "op": "string",
        "seq": "bigint",
        "work_order_id": "string",
        "equipment_id": "string",
        "part_id": "string",
        "status": "string",
        "priority": "int",
        "opened_at": "timestamp",
        "closed_at": "timestamp",
    },
    required=("op", "seq", "work_order_id"),
    rules={
        "has_equipment": "equipment_id is not null",
        "has_opened_at": "opened_at is not null",
        "known_status": "status in ('open', 'waiting_parts', 'closed')",
        "priority_1_to_5": "priority between 1 and 5",
        "closed_after_opened": "closed_at is null or closed_at >= opened_at",
        "closed_has_date": "status <> 'closed' or closed_at is not null",
    },
    skip_rules_when="op = 'D'",
)


@dataclass
class Validated:
    good: DataFrame
    bad: DataFrame
    unexpected_columns: list[str]


def validate(raw: DataFrame, contract: Contract) -> Validated:
    present = {c for c in raw.columns if c != "_corrupt_record"}
    missing = [c for c in contract.required if c not in present]
    if missing:
        raise SchemaError(f"{contract.name}: required columns missing: {missing}")

    def text(col: str):
        return F.col(col) if col in present else F.lit(None).cast("string")

    corrupt = (
        F.col("_corrupt_record") if "_corrupt_record" in raw.columns else F.lit(None).cast("string")
    )
    typed = raw.select(
        *[text(c).cast(t).alias(c) for c, t in contract.columns.items()],
        F.struct(*[text(c).alias(c) for c in contract.columns], corrupt.alias("_corrupt")).alias(
            "_raw"
        ),
    )

    rules_apply = ~F.coalesce(F.expr(contract.skip_rules_when), F.lit(False))
    reasons = [F.when(F.col("_raw._corrupt").isNotNull(), F.lit("unparseable_record"))]
    for c in contract.columns:
        reasons.append(
            F.when(F.col(f"_raw.{c}").isNotNull() & F.col(c).isNull(), F.lit(f"bad_type:{c}"))
        )
    for c in contract.required:
        reasons.append(F.when(F.col(f"_raw.{c}").isNull(), F.lit(f"missing:{c}")))
    if "op" in contract.columns:
        reasons.append(F.when(~F.col("op").isin("I", "U", "D"), F.lit("unknown_op")))
    for name, sql in contract.rules.items():
        passed = F.coalesce(F.expr(sql), F.lit(False))  # NULL counts as a failure
        reasons.append(F.when(rules_apply & ~passed, F.lit(name)))

    # concat_ws drops NULLs, leaving only the reasons that fired.
    checked = typed.withColumn("_reasons", F.concat_ws(",", *reasons))
    return Validated(
        good=checked.filter("_reasons = ''").drop("_raw", "_reasons"),
        bad=checked.filter("_reasons <> ''").select(
            F.to_json("_raw").alias("record"), F.col("_reasons").alias("reasons")
        ),
        unexpected_columns=sorted(present - set(contract.columns)),
    )
