# Runbook

Pipeline logs are one JSON object per line. Search by `event`.

## The Glue job failed

| Error | Meaning | Do this |
|---|---|---|
| `SchemaError` | The source dropped a required column | Ask the source owner. If the change is intended, update `contracts.py` |
| `DataQualityError: ... rows rejected` | Over 25% of a source was bad | Read `quarantine/<source>/batch=<id>`; the `reasons` column says why |
| `DataQualityError: ... empty` | The full extract had no usable rows | Request the file again |

Nothing from the failed source was merged. Fix the file in `landing/<batch>/` and run the job
again: the batch is still pending, and repeating the parts that succeeded is safe.

## Reload a batch

Delete `_batches/<batch>` and run the job. Rows newer than that batch are kept, except for
equipment: it is a full extract, so reloading an old batch restores the old list. Reload every
later batch too.

## Undo a bad silver or gold table

The last three versions are kept:

```python
VersionedTable(spark, "s3://<lake>/silver/parts").rollback(4)
```

Then fix the cause before the next run.

## A guardrail alert arrived

1. Check `actor` in the message: who or what made the change?
2. `fixed` means the setting is restored. Still ask why it happened.
3. `failed` means the risk is still there. Fix it by hand, then read the error.
4. `reported` means audit mode: nothing was changed.

If the change was legitimate, change the Terraform and the rule together. Otherwise the guardrail
will keep reverting it.

## Messages in the dead-letter queue

The guardrail failed repeatedly on an event. Read the Lambda log, fix the cause, then invoke the
function with `{"detail": {}}` to run a full sweep.
