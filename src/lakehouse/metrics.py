"""Structured JSON logs, plus CloudWatch metrics when a namespace is configured."""

import json
import sys
from datetime import datetime, timezone


class Metrics:
    def __init__(self, namespace: str | None = None):
        self.namespace = namespace
        self.events: list[dict] = []

    def log(self, event: str, **fields) -> None:
        record = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        self.events.append(record)
        print(json.dumps(record, default=str), file=sys.stdout, flush=True)

    def count(self, name: str, value: float, source: str) -> None:
        self.log("metric", name=name, value=value, source=source)
        if self.namespace:
            import boto3

            boto3.client("cloudwatch").put_metric_data(
                Namespace=self.namespace,
                MetricData=[
                    # Published with and without the dimension: alarms watch the total.
                    {"MetricName": name, "Value": value, "Unit": "Count"},
                    {
                        "MetricName": name,
                        "Value": value,
                        "Unit": "Count",
                        "Dimensions": [{"Name": "Source", "Value": source}],
                    },
                ],
            )
