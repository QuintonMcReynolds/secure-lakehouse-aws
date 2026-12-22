"""AWS Glue entry point. Local runs use `python -m lakehouse.pipeline` instead."""

import sys

from awsglue.utils import getResolvedOptions
from pyspark.sql import SparkSession

from lakehouse.metrics import Metrics
from lakehouse.pipeline import Pipeline

args = getResolvedOptions(sys.argv, ["lake_root", "catalog_db", "metrics_namespace"])
spark = SparkSession.builder.enableHiveSupport().getOrCreate()
Pipeline(
    spark, args["lake_root"], Metrics(args["metrics_namespace"]), catalog_db=args["catalog_db"]
).run()
