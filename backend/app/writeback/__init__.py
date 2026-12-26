"""Write-back (M5): every TMS write goes through a transactional outbox (tms_writes).

  outbox.enqueue_write   record the intent + a stored idempotency key (caller's transaction)
  executor.execute_write claim → send with the stored key → verify if the response was lost → settle
  retry_job              every 30 s: crash recovery for stale in_flight rows + due retries
  verify.effect_present  read-after-write check against GET /v1/shipments/{awb}
  optout                 local suppression first, TMS opt-out via the outbox
  executor.register_settlement_handler  how M4B learns that a write settled

app.main registers the orchestrator's settlement handler, which feeds WriteSucceeded/WriteFailed
back into core.step().
"""
