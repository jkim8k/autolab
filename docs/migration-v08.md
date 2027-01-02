# Migrating from AutoLab v0.7.1 to v0.8 (Copy Restore, Verification & Rollback)

This runbook covers non-destructive migration of an existing `v0.7.1` research home (`AUTOLAB_HOME`), SHA-256 hash verification on a separate copy, rebuildable `metrics_index` regeneration, and safe rollback to the preserved original ledger.

> **Core Safety Principle**: Never mutate the original `v0.7.1` home in place during migration, and **do not assume older AutoLab versions interpret newer v0.8 events** (구버전이 신규 이벤트를 해석한다고 가정하지 않는다). Always migrate onto a verified copy and keep the original `v0.7.1` home preserved until rollout is confirmed.

---

## 1. Stop Active Writes on the Source Home
Before taking a snapshot, make sure no experiments, detached runs, or `--agent`/`--manage` Studio writers are mutating `<v071_home>`:

```bash
# Confirm no active experiments remain in running state
autolab-p --home <v071_home> list --state running
```

`autolab-p migrate-verify` also checks `<v071_home>/locks/*.lock` and fails closed with `source_active_writes` if any writer lock is currently held.

---

## 2. Backup, Restore to Copy, Cross-Check Hashes & Rebuild Index
Run `migrate-verify` against a fresh empty destination directory (`<v08_copy_home>`):

```bash
autolab-p migrate-verify \
  --source <v071_home> \
  --dest <v08_copy_home> \
  --backup-dir <verified_backup_dir>
```

What `migrate-verify` guarantees automatically:
1. **Unmodified source**: Opens `<v071_home>` read-only, creates a verified backup (`autolab.sqlite`, content-addressed `artifacts/`, `environments/`, `overviews/`, `problems/`, `decisions/`, `imports/`, `project_runs/`, `auto_runs/`, `robodojo_evals/`, `studio_chat.jsonl`), and checks that `<v071_home>/autolab.sqlite` SHA-256 is byte-identical before and after.
2. **Backup integrity**: Runs `autolab-p verify <verified_backup_dir>` (`PRAGMA integrity_check`, `foreign_key_check`, conclusion digests, every artifact blob SHA-256, and every extension manifest digest).
3. **Copy restore**: Restores the verified backup (+ `pool.yaml` and `workspaces/` when present) into `<v08_copy_home>`.
4. **Full parity cross-check**: Verifies exact parity between `<v071_home>` and `<v08_copy_home>` for:
   - `counts_match`: experiment count/IDs, run count/IDs, and problem count/IDs
   - `hashes_match`: every sealed artifact blob SHA-256 in `<dest>/artifacts/` and every run output manifest
   - `decisions_match`: every recorded decision & `evidence_refs`
5. **Fresh index rebuild**: Does **not** copy stale caches; runs `autolab-p --home <v08_copy_home> index rebuild` to rebuild `<v08_copy_home>/index/<run_id>.json` from sealed source artifacts (`incomplete_runs == 0`).

You can also re-run manual index rebuilds at any time without touching the ledger:
```bash
autolab-p --home <v08_copy_home> index rebuild
```

---

## 3. Open Studio on the Migrated Copy
Start local read-only Studio against `<v08_copy_home>` (Zero-CDN, Zero-JS, `127.0.0.1` loopback):
```bash
autolab-p --home <v08_copy_home> ui
# Or enable local human decision recording (--manage) without enabling agent chat:
autolab-p --home <v08_copy_home> ui --manage
```

Verify that existing experiments, sealed artifacts, and past decision `evidence_refs` open cleanly before retiring `<v071_home>`.

---

## 4. Rollback Procedure (Returning to Preserved `v0.7.1`)
Because **older AutoLab releases do not interpret newer v0.8 events or schemas**, do **not** point a `v0.7.1` binary directly at a mutated `v0.8` home. Instead:

1. Export any new human decisions recorded on `<v08_copy_home>` to a portable, SHA-256-signed JSON file:
   ```bash
   autolab-p rollback-export \
     --home <v08_copy_home> \
     --out ./v08-new-decisions.json
   ```
   (Optional filters: `--problem <problem_id>`, `--since-ts <unix_epoch>`.)
2. Switch `AUTOLAB_HOME` back to the **preserved, unmodified `<v071_home>`** (or a fresh copy of `<verified_backup_dir>`):
   ```bash
   export AUTOLAB_HOME=<v071_home>
   autolab-p list
   ```
3. Retain `./v08-new-decisions.json` as the auditable record of decisions made during the v0.8 trial (`export_digest`, `approved_baselines`, `evidence_refs`, `reason`, `conditions`).
