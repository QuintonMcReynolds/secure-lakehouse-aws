"""Runs every landing batch that hasn't been processed yet, oldest first.

Layout under the lake root:
    landing/<batch_id>/equipment.csv      full extract (flat file)
    landing/<batch_id>/parts.json         incremental API response (nested JSON)
    landing/<batch_id>/work_orders.jsonl  database change feed (CDC: insert, update, delete)
    bronze/  silver/  gold/  quarantine/  _batches/
"""

import argparse
import time

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from .contracts import EQUIPMENT, PARTS, WORK_ORDERS, Contract, validate
from .gold import GOLD_TABLES, ORPHAN_ORDERS
from .java import require_java
from .merge import merge_latest
from .metrics import Metrics
from .storage import Storage
from .tables import VersionedTable

MAX_REJECT_RATE = 0.25


class DataQualityError(Exception):
    """Too much of a batch was bad, so nothing from that source was merged."""


def read_equipment(spark: SparkSession, path: str) -> DataFrame:
    return spark.read.option("header", True).csv(path)


def read_parts(spark: SparkSession, path: str) -> DataFrame:
    raw = spark.read.option("multiLine", True).option("primitivesAsString", True).json(path)
    item = raw.select(F.explode("items").alias("i"))
    return item.select(
        F.col("i.id").alias("part_id"),
        "i.description",
        F.col("i.stock.on_hand").alias("on_hand"),
        F.col("i.stock.reorder_point").alias("reorder_point"),
        "i.updated_at",
    )


def read_work_orders(spark: SparkSession, path: str) -> DataFrame:
    # cache(): Spark can't query the corrupt-record column straight from a JSON file.
    return spark.read.option("primitivesAsString", True).json(path).cache()


# source file -> (reader, contract, is it a full extract?)
SOURCES = {
    "equipment.csv": (read_equipment, EQUIPMENT, True),
    "parts.json": (read_parts, PARTS, False),
    "work_orders.jsonl": (read_work_orders, WORK_ORDERS, False),
}


class Pipeline:
    def __init__(
        self,
        spark: SparkSession,
        root: str,
        metrics: Metrics | None = None,
        catalog_db: str | None = None,
    ):
        self.spark = spark
        self.root = root.rstrip("/")
        self.metrics = metrics or Metrics()
        self.storage = Storage(spark)
        self.catalog_db = catalog_db
        spark.conf.set("spark.sql.session.timeZone", "UTC")

    def table(self, layer: str, name: str) -> VersionedTable:
        return VersionedTable(self.spark, f"{self.root}/{layer}/{name}")

    def pending_batches(self) -> list[str]:
        return [
            b
            for b in self.storage.list_dirs(f"{self.root}/landing")
            if not self.storage.exists(f"{self.root}/_batches/{b}")
        ]

    def run(self) -> list[str]:
        batches = self.pending_batches()
        self.metrics.log("run_started", pending=batches)
        for batch in batches:
            started = time.monotonic()
            for file, (reader, contract, full) in SOURCES.items():
                path = f"{self.root}/landing/{batch}/{file}"
                if self.storage.exists(path):
                    self.load(batch, reader(self.spark, path), contract, full)
            # Written last: if anything above fails, the batch stays pending and is safe to rerun.
            self.storage.write_text(f"{self.root}/_batches/{batch}", "done")
            self.metrics.log(
                "batch_done", batch=batch, seconds=round(time.monotonic() - started, 1)
            )
        if batches:
            self.build_gold()
        return batches

    def load(self, batch: str, raw: DataFrame, contract: Contract, full: bool) -> None:
        name = contract.name
        # Bronze keeps the source as received. Overwriting one batch folder makes reruns safe.
        raw.write.mode("overwrite").json(f"{self.root}/bronze/{name}/batch={batch}")

        checked = validate(raw, contract)
        if checked.unexpected_columns:
            self.metrics.log("schema_drift", source=name, columns=checked.unexpected_columns)

        good, bad = checked.good.cache(), checked.bad.cache()
        n_good, n_bad = good.count(), bad.count()
        total = n_good + n_bad
        if n_bad:
            bad.write.mode("overwrite").json(f"{self.root}/quarantine/{name}/batch={batch}")
        self.metrics.count("RowsAccepted", n_good, name)
        self.metrics.count("RowsQuarantined", n_bad, name)

        if total and n_bad / total > MAX_REJECT_RATE:
            raise DataQualityError(f"{name}: {n_bad} of {total} rows rejected in batch {batch}")
        if full and n_good == 0:
            raise DataQualityError(f"{name}: full extract is empty; refusing to wipe the table")

        table = self.table("silver", name)
        current = None if full else table.read()
        version = table.write(merge_latest(current, good, contract.key, contract.order_by))
        self.metrics.log("silver_committed", source=name, batch=batch, version=version)
        good.unpersist()
        bad.unpersist()

    def register_views(self) -> bool:
        for contract in (EQUIPMENT, PARTS, WORK_ORDERS):
            df = self.table("silver", contract.name).read()
            if df is None:
                self.metrics.log("gold_skipped", missing=contract.name)
                return False
            if "op" in df.columns:
                df = df.filter("op <> 'D'")  # hide deleted records
            df.createOrReplaceTempView(contract.name)
        return True

    def build_gold(self) -> None:
        if not self.register_views():
            return
        orphans = self.spark.sql(ORPHAN_ORDERS).first()["n"]
        self.metrics.count("OrphanWorkOrders", orphans, "work_orders")
        for name, sql in GOLD_TABLES.items():
            table = self.table("gold", name)
            table.write(self.spark.sql(sql).coalesce(1))
            if self.catalog_db:
                self.publish(name, table.location)

    def publish(self, name: str, location: str) -> None:
        """Point the catalog table that analysts query at the new version."""
        target = f"{self.catalog_db}.{name}"
        self.spark.sql(f"CREATE TABLE IF NOT EXISTS {target} USING parquet LOCATION '{location}'")
        self.spark.sql(f"ALTER TABLE {target} SET LOCATION '{location}'")
        self.spark.sql(f"REFRESH TABLE {target}")


def local_spark() -> SparkSession:
    require_java()
    return (
        SparkSession.builder.master("local[2]")
        .appName("secure-lakehouse")
        .config("spark.sql.shuffle.partitions", 4)
        .config("spark.ui.enabled", False)
        .config("spark.driver.bindAddress", "127.0.0.1")
        .config("spark.driver.host", "127.0.0.1")
        .getOrCreate()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="data/lake")
    args = parser.parse_args()
    spark = local_spark()
    spark.sparkContext.setLogLevel("ERROR")
    pipeline = Pipeline(spark, args.root)
    pipeline.run()
    for name in GOLD_TABLES:
        df = pipeline.table("gold", name).read()
        if df is not None:
            print(f"\n{name}")
            df.orderBy(df.columns[0]).show(truncate=False)
    spark.stop()


if __name__ == "__main__":
    main()
