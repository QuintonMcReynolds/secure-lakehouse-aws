"""Versioned Parquet tables.

Each write creates a new `v=N` folder, then flips a one-line `_CURRENT` pointer. Readers follow
the pointer, so a job that dies halfway through never exposes partial data, and the previous
versions stay available for rollback.

This assumes ONE writer at a time (the Glue job sets max_concurrent_runs = 1). Delta Lake or
Iceberg would be the choice if several jobs had to write the same table.
"""

import json

from pyspark.sql import DataFrame, SparkSession

from .storage import Storage

KEEP_VERSIONS = 3


class VersionedTable:
    def __init__(self, spark: SparkSession, path: str):
        self.spark = spark
        self.path = path.rstrip("/")
        self.storage = Storage(spark)

    @property
    def version(self) -> int | None:
        pointer = f"{self.path}/_CURRENT"
        if not self.storage.exists(pointer):
            return None
        return json.loads(self.storage.read_text(pointer))["version"]

    @property
    def location(self) -> str:
        if self.version is None:
            raise FileNotFoundError(f"table has never been written: {self.path}")
        return f"{self.path}/v={self.version}"

    def read(self) -> DataFrame | None:
        return None if self.version is None else self.spark.read.parquet(self.location)

    def write(self, df: DataFrame) -> int:
        new = (self.version or 0) + 1
        df.write.mode("overwrite").parquet(f"{self.path}/v={new}")
        self._point_to(new)
        self._vacuum(new)
        return new

    def rollback(self, version: int) -> None:
        if not self.storage.exists(f"{self.path}/v={version}/_SUCCESS"):
            raise ValueError(f"version {version} is not available in {self.path}")
        self._point_to(version)

    def _point_to(self, version: int) -> None:
        self.storage.write_text(f"{self.path}/_CURRENT", json.dumps({"version": version}))

    def _vacuum(self, current: int) -> None:
        for name in self.storage.list_dirs(self.path):
            if name.startswith("v=") and int(name[2:]) <= current - KEEP_VERSIONS:
                self.storage.delete(f"{self.path}/{name}")
