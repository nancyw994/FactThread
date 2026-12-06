# Cancellation semantics

Release Readiness Sprint, item B. Applies to single checks (`web/check_server.py`, `App`) and to article
batches (`web/articles.py`, `ArticleJobs`).

## Two statuses

| What | Where | Values |
|---|---|---|
| The status the user sees | `view.status` / `runs.status` (article: `cancelled: true`) | `running`, `cancelling`, `done`, `cancelled`, `error`, ... |
| The provider's own result for the request in flight | `view.cancel.provider_status` / `runs.meta.cancel` (article: `cancel_record.provider_status`) | `completed`, `timeout`, `rate_limited`, `model_error`, `error:<Type>`, `stopped_before_next_request`, `not_sent` |

If a cancel was accepted before the job finished:

* the job's final status is `cancelled`, even when the request in flight then timed out, failed or completed;
* the provider's real result and its short error text are kept in `meta.cancel` (persisted, restored after a restart);
* a verdict that comes back after the cancel is never published (`verdict`/`explanation` stay empty;
  `verdict_discarded: true` records that an answer arrived and was dropped);
* the underlying error is still written to the server log (`security.log_exception`), cancel or not;
* requests already sent still count against quota: the scheduler charges an in-flight request when it is
  cancelled and records `provider: <status>` in the outcome's detail. Only requests cancelled before they
  were sent get a refund;
* nothing is resent automatically. A ledger entry left `in_flight`/`unknown` still needs an explicit `resolve()`.

## Race rule

`cancel()` and the worker's final decision both run under the same lock (`App.lock`, `ArticleJobs.lock`).

1. `cancel()` is accepted only while the job is `running`. It sets the cancellation token, and the job moves to
   `cancelling`.
2. When the worker finishes (normal return, `Cancelled`, or any other exception), it takes the lock and reads
   the token. If the token is set, the job ends `cancelled`. Otherwise it ends `done` or `error` as before.
3. If the worker finished first, `cancel()` finds the job no longer running and returns `409 not_running`. The
   finished result stands.

So the outcome is decided by which of the two takes the lock first, and both orders give a consistent state.

## A timeout with no cancel

A timeout, or any other provider failure, with no cancel request still ends as `error`. No `cancel` block is
added, so views and stored runs without a cancel are byte-for-byte what they were before. The flag-off parity
test still passes.

## Tests

* `tests/test_cancellation_semantics.py`: job and article races (cancel then timeout, error or completion;
  timeout without a cancel; completion before the cancel returns 409; the result after a restart), scheduler
  accounting, the UI helper, and offline end-to-end HTTP runs with the dry-run `timeout` scenario, both
  direct and through the scheduler, under the no-network guard.
