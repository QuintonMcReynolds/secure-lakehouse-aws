import json
import shutil

import pytest
from generate_data import generate

from lakehouse.contracts import EQUIPMENT, WORK_ORDERS, SchemaError, validate
from lakehouse.merge import merge_latest
from lakehouse.metrics import Metrics
from lakehouse.pipeline import DataQualityError, Pipeline
from lakehouse.tables import VersionedTable


@pytest.fixture(scope="module")
def lake(spark, tmp_path_factory):
    root = tmp_path_factory.mktemp("lake")
    generate(root)
    pipeline = Pipeline(spark, str(root))
    pipeline.run()
    return root, pipeline


def rows(df):
    return sorted(map(tuple, df.collect()), key=str)


def test_cdc_matches_an_independent_replay(lake):
    """Recompute the final state in plain Python and compare it with what Spark produced."""
    root, pipeline = lake
    state = {}
    for file in sorted(root.glob("landing/*/work_orders.jsonl")):
        for line in file.read_text().splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e["priority"] == "urgent" or e["status"] == "lost":
                continue
            if e["seq"] > state.get(e["work_order_id"], {"seq": -1})["seq"]:
                state[e["work_order_id"]] = e
    expected = {k: (e["op"], e["status"], e["priority"]) for k, e in state.items()}

    silver = pipeline.table("silver", "work_orders").read()
    actual = {r.work_order_id: (r.op, r.status, r.priority) for r in silver.collect()}
    assert actual == expected
    assert any(op == "D" for op, *_ in actual.values())


def test_readiness_matches_an_independent_count(lake, spark):
    _, pipeline = lake
    equipment = {
        r.equipment_id: r.unit for r in pipeline.table("silver", "equipment").read().collect()
    }  # noqa: E501
    orders = pipeline.table("silver", "work_orders").read().collect()
    live = [o for o in orders if o.op != "D" and o.status != "closed"]
    down = {o.equipment_id for o in live if o.priority <= 2}
    for r in pipeline.table("gold", "readiness_by_unit").read().collect():
        assert r.equipment_count == sum(u == r.unit for u in equipment.values())
        assert r.open_orders == sum(equipment[o.equipment_id] == r.unit for o in live)
        assert r.equipment_down == sum(equipment[e] == r.unit for e in down)


def test_bad_rows_are_quarantined_with_reasons(lake, spark):
    root, _ = lake
    bad = spark.read.json(f"{root}/quarantine/work_orders/batch=2026-01-07").collect()
    reasons = " ".join(r.reasons for r in bad)
    assert len(bad) == 3
    for expected in ("bad_type:priority", "known_status", "unparseable_record"):
        assert expected in reasons


def test_replaying_a_batch_changes_nothing(lake):
    root, pipeline = lake
    before = rows(pipeline.table("silver", "work_orders").read())
    (root / "_batches" / "2026-01-06").unlink()
    assert pipeline.run() == ["2026-01-06"]
    assert rows(pipeline.table("silver", "work_orders").read()) == before
    assert pipeline.run() == []


def test_late_update_cannot_revive_a_deleted_row(spark):
    cols = "id string, op string, seq bigint"
    current = spark.createDataFrame([("a", "D", 5)], cols)
    late = spark.createDataFrame([("a", "U", 4)], cols)
    assert rows(merge_latest(current, late, "id", "seq")) == [("a", "D", 5)]


def equipment_csv(folder, body, header="equipment_id,unit,category,in_service_date,updated_at"):
    folder.mkdir(parents=True)
    (folder / "equipment.csv").write_text(header + "\n" + body)


GOOD_ROW = "EQ1,alpha,radio,2020-01-01,2026-01-01T00:00:00Z\n"


def test_mostly_bad_batch_is_refused_and_stays_pending(spark, tmp_path):
    pipeline = Pipeline(spark, str(tmp_path))
    equipment_csv(tmp_path / "landing/1", GOOD_ROW)
    pipeline.run()
    equipment_csv(tmp_path / "landing/2", GOOD_ROW + "EQ2,alpha,toaster,x,y\n")
    with pytest.raises(DataQualityError):
        pipeline.run()
    assert pipeline.table("silver", "equipment").version == 1
    assert pipeline.pending_batches() == ["2"]


def test_empty_full_extract_cannot_wipe_the_table(spark, tmp_path):
    pipeline = Pipeline(spark, str(tmp_path))
    equipment_csv(tmp_path / "landing/1", GOOD_ROW)
    pipeline.run()
    equipment_csv(tmp_path / "landing/2", "")
    with pytest.raises(DataQualityError):
        pipeline.run()
    assert pipeline.table("silver", "equipment").read().count() == 1


def test_schema_drift(spark, tmp_path):
    raw = spark.createDataFrame(
        [("EQ1", "alpha", "radio", "2020-01-01", "2026-01-01T00:00:00Z", "new")],
        "equipment_id string, unit string, category string, in_service_date string,"
        " updated_at string, colour string",
    )
    result = validate(raw, EQUIPMENT)
    assert result.unexpected_columns == ["colour"]
    assert result.good.count() == 1
    with pytest.raises(SchemaError):
        validate(raw.drop("unit"), EQUIPMENT)


def test_delete_only_needs_key_and_sequence(spark):
    raw = spark.createDataFrame([("D", "9", "WO1")], "op string, seq string, work_order_id string")
    assert validate(raw, WORK_ORDERS).good.count() == 1


def test_interrupted_write_is_invisible_and_rollback_works(spark, tmp_path):
    table = VersionedTable(spark, str(tmp_path / "t"))
    for n in range(1, 5):
        table.write(spark.range(n))
    shutil.copytree(tmp_path / "t/v=4", tmp_path / "t/v=5")  # crashed before the pointer moved
    assert table.read().count() == 4
    table.rollback(3)
    assert table.read().count() == 3
    with pytest.raises(ValueError):
        table.rollback(1)  # already cleaned up


def test_catalog_points_at_the_latest_version(spark, tmp_path):
    spark.sql("CREATE DATABASE IF NOT EXISTS gold_test")
    generate(tmp_path, equipment=20, orders=40)
    pipeline = Pipeline(spark, str(tmp_path), catalog_db="gold_test")
    pipeline.run()
    (tmp_path / "_batches" / "2026-01-07").unlink()
    pipeline.run()
    published = rows(spark.table("gold_test.readiness_by_unit"))
    table = pipeline.table("gold", "readiness_by_unit")
    assert table.version == 2
    assert published == rows(table.read())
    assert "v=2" in spark.table("gold_test.readiness_by_unit").inputFiles()[0]
    spark.sql("DROP DATABASE gold_test CASCADE")


def test_metrics_reach_cloudwatch():
    import boto3
    from moto import mock_aws

    with mock_aws():
        Metrics("Lake").count("RowsQuarantined", 3, "parts")
        found = boto3.client("cloudwatch").list_metrics(Namespace="Lake")["Metrics"]
    assert sorted(len(m["Dimensions"]) for m in found) == [0, 1]
