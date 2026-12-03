# Runbook: monitoring and alerts

**Use when:** an Alertmanager page arrives, or you want to check how the stack is doing.
**Stack:** Prometheus + Alertmanager + Grafana (self-hosted, free) — `docker compose --profile monitoring up -d`.

## Alert inventory

| Alert | Severity | When | Responds by |
|---|---|---|---|
| `AabApiDown` | page | `up{job="aab-api"} == 0` for 10 s | `docker compose ps api`; `docker compose logs api`; restart if wedged |
| `AabApiLatencyHigh` | warning | p95 route latency > 3 s for 5 m | Grafana dashboard; look for a slow route; check the worker |
| `AabApiErrorRateHigh` | warning | 5xx rate > 2% of traffic | `GET /api/v1/admin/jobs?state=failed`; review job events |
| `AabJobsTerminalFailures` | warning | job events `failed` rate > 0 for 15 m | `GET /api/v1/admin/jobs`; review the audit log |
| `AabJobsDeadLetter` | page | job events `dead` rate > 0 | Job events; admin retry if the path is wrong |
| `AabQueueStuck` | page | jobs in `queued` > 0 for 30 m | Worker may be dead: `docker compose ps worker`, `docker compose logs worker`; `requeued` events (worker loss) should clear it |
| `AabWorkerLoopErrors` | warning | `aab_worker_loop_errors_total` rate > 0 | Check worker logs for the underlying exception |

## Reading an alert

1. Open Grafana (`:3001`) — dashboards **Open Audio Book — API** and **— Worker** show the
   live series: `up`, `aab_jobs_by_state`, `aab_job_events_total`, `aab_media_bytes`, etc.
2. Follow the `runbook_url` in the alert to this page.
3. Check the logs: `docker compose logs --since 30m api worker` — grep for the kind/target id
   in the alert.

## Responding

- **Acknowledge** in Alertmanager if you've taken ownership (for repeatable alerts, e.g. false
  positives during bulk imports, suppress until the next repeat window).
- **Adjust** thresholds in `infra/monitoring/prometheus/alerts.yml` when an alert is persistently
  noisy; `docker compose restart prometheus alertmanager` to reload.
- **Escalate**: if `AabApiDown` persists > 30 min, or a `AabQueueStuck` doesn't clear after
  `docker compose restart worker`, restart the stack: `docker compose restart api worker`.

## Changing alert rules

Edit `infra/monitoring/prometheus/alerts.yml` and reload:

```bash
docker compose --profile monitoring up -d prometheus
docker compose restart alertmanager
```

Metric families to know (all from `aab_metrics` + `aab_db.metric_samples`):

- `aab_http_requests_total{method,route,status}` — counter
- `aab_http_request_duration_seconds_bucket/sum/count{method,route,le}` — histogram
- `aab_jobs_by_state{state}` — gauge
- `aab_job_events_total{event}` — counter (queued, claimed, succeeded, failed, requeued, …)
- `aab_works_by_status{status}`, `aab_users_total`, `aab_media_bytes` — gauges
- `aab_worker_ticks_total`, `aab_worker_loop_errors_total`, `aab_worker_jobs_handled_total{kind}`

Raw metrics: `curl -s -H "Authorization: Bearer $AAB_METRICS_TOKEN" http://api:8000/api/v1/metrics`
(from inside the network) and the same header for `http://worker:9100/metrics`. Prometheus
reads `AAB_METRICS_TOKEN` from its environment and sends it to both targets.
