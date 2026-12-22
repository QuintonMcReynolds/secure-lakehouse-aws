"""The merge used for full loads, incremental loads and CDC."""

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F


def merge_latest(
    current: DataFrame | None, incoming: DataFrame, key: str, order_by: str
) -> DataFrame:
    """Keep the newest row per key.

    The result depends only on `order_by`, not on arrival order. Replaying a batch changes
    nothing, and a late event can't overwrite a newer one. Deletes must be kept as rows
    (tombstones); otherwise a late update could bring a deleted record back.
    """
    rows = incoming if current is None else current.unionByName(incoming)
    # The hash is a tie-breaker, so equal order_by values always resolve the same way.
    newest = Window.partitionBy(key).orderBy(
        F.col(order_by).desc(), F.xxhash64(*sorted(rows.columns))
    )
    return rows.withColumn("_rank", F.row_number().over(newest)).filter("_rank = 1").drop("_rank")
