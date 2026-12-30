# AI Duo Chat — deployment and operations runbook

This runbook is for the restricted hosted beta. It is not approval to deploy, enable public registration, or spend money on infrastructure. Complete the steps in a staging service first; make production changes only after the repository owner approves them.

## 1. Current safe state

- Repository: private `dkkantharaju/ai-duo-chat-release`.
- Release branch: `public-release-preparation`.
- PR #1 must remain unmerged until explicitly approved.
- `ACCESS_MODE` defaults to `invite_only`; keep it set to `invite_only`.
- Staging inventory verified 2026-12-29: web service ai-duo-chat-release-gate3 uses the AI_DUO_USAGE_DATABASE_URL environment-variable key and connects to Render Postgres ai-duo-chat-release-gate3-db (dpg-dcpncgu8bjmc73f64q8g-a). The database is on the Free plan, has a 1 GB limit, and expires 2027-01-28. Render Free Postgres has no managed backups or point-in-time recovery; treat it as temporary test infrastructure only. See [Render Free instance limits](https://render.com/docs/free) and [Postgres recovery and backups](https://render.com/docs/postgresql-backups).
- Do not add shared `OPENAI_API_KEY` or `GEMINI_API_KEY` environment variables. This project uses user-supplied BYOK keys.
- Do not set public registration, scale instances, change the active OAuth cookie secret, or deploy while the SQLite database is the active backend.

## 2. Render secret configuration

In the Render service's Secret Files, use a `secrets.toml` containing the real values. Keep this file out of Git.

```toml
ALLOWED_EMAILS = ["approved-user@example.com"]
ADMIN_EMAILS = ["verified-admin@example.com"]
ACCESS_MODE = "invite_only"

[auth]
redirect_uri = "https://YOUR-CUSTOM-HOSTNAME/oauth2callback"
cookie_secret = "REPLACE_WITH_A_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS"
client_id = "YOUR_GOOGLE_OAUTH_WEB_CLIENT_ID"
client_secret = "YOUR_GOOGLE_OAUTH_WEB_CLIENT_SECRET"
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
```

Requirements:

1. `ADMIN_EMAILS` must contain 1–10 verified Google identities. Use a separate account from ordinary testing if possible.
2. `ALLOWED_EMAILS` must contain 1–50 approved identities while invite-only mode is active.
3. Register the exact `redirect_uri` in the Google OAuth Web client.
4. Keep the existing `cookie_secret` stable while retaining the usage database. Changing it changes HMAC identity hashes and makes existing per-user records unrecognizable.
5. Store database URLs as Render secret environment variables, not in this file or the repository.

## 3. Select one persistent usage backend

Configure exactly one backend.

### Single-instance SQLite beta

- Attach a Render persistent disk at `/var/data`.
- Set `AI_DUO_USAGE_DB=/var/data/usage.sqlite3`.
- Keep exactly one running application instance.
- Confirm the disk mount and write permissions before starting the service.

### Multi-instance PostgreSQL

- Provision a managed PostgreSQL database using an approved provider and plan.
- Set `AI_DUO_USAGE_DATABASE_URL` as a secret environment variable.
- Remove `AI_DUO_USAGE_DB`; the app intentionally fails closed when both are set.
- Configure TLS/network access, least-privilege credentials, backups, alerting and restore testing.
- The app creates the PostgreSQL usage schema during startup. Test this in a staging database first.
- Do not scale to multiple replicas until the PostgreSQL backend is verified in the hosted environment.

### SQLite-to-PostgreSQL migration

The migration utility is deliberately dry-run-first. Back up the SQLite disk and the target PostgreSQL database before applying anything.

1. Stop application traffic or enter a maintenance window. No usage writes may occur while the migration snapshot is taken.
2. Ensure the source disk is mounted and the PostgreSQL connection URL is available in the operator's environment.
3. Run a read-only dry-run:

   ```bash
   python migrate_usage_sqlite_to_postgres.py \
     --sqlite-path /var/data/usage.sqlite3
   ```

4. Review the source row counts and confirm the destination is empty of usage records. The tool refuses a populated target.
5. During the maintenance window, apply the migration:

   ```bash
   python migrate_usage_sqlite_to_postgres.py \
     --sqlite-path /var/data/usage.sqlite3 \
     --apply
   ```

6. Verify the reported copied counts, admin snapshot, provider-call counters, active-user count, denial telemetry, and suspended-account state.
7. Only after verification, set `AI_DUO_USAGE_DATABASE_URL`, remove `AI_DUO_USAGE_DB`, and start the PostgreSQL-backed application.
8. Keep the SQLite disk and its backup unchanged until the new deployment passes acceptance checks and the rollback window has expired.

The utility preserves HMAC identity hashes and event IDs; it does not need or request user email addresses or the OAuth cookie secret. It refuses to overwrite existing destination usage records. It is not a live replication tool, so traffic must remain stopped during the final snapshot and copy.


## 4. Gate 6 — data retention, backup and restore

### Data isolation and retention policy

- User identity is normalized and transformed into a keyed HMAC before it is stored. Raw user email addresses are not written to the usage tables.
- Usage events and aggregated denial telemetry are retained for up to 48 hours. Expired rows are purged when a chat/provider reservation or an admin usage snapshot runs.
- Inactive usage profiles and their associated events are purged after 30 days of inactivity on those same maintenance paths.
- Suspension markers are an explicit administrator access-control decision. They remain until an administrator restores the account or the user deletes app data; they are not covered by the 30-day inactive-profile TTL.
- Chat history and provider API keys are held in the active Streamlit session only. Neither is stored in the usage database.
- A user's app-data deletion removes that user's usage profile, usage events, denial telemetry, and suspension marker in one database transaction. It also clears session keys/history and signs the user out. It does not revoke provider-issued API keys or delete provider-side/hosting logs.

### Current staging database constraint (verified 2026-12-29)

The connected staging database is ai-duo-chat-release-gate3-db (dpg-dcpncgu8bjmc73f64q8g-a). It is a Render Free Postgres instance with a 1 GB limit and an expiry date of 2027-01-28. Render's Free Postgres plan does not provide managed backups, point-in-time recovery, or managed connection pooling. The database IP allowlist currently contains only the three Render connector egress addresses (216.24.60.108/32, 216.24.60.109/32, and 216.24.60.110/32). The read-only Render database query tool can access the database through this path. This does not establish a pg_dump-capable operator workstation path or a separate-database restore path; neither has been validated. Do not claim backup/restore acceptance for this database.

Before Gate 6 can pass for a release candidate, select one of these approved persistence arrangements:

1. Upgrade/provision a paid managed PostgreSQL instance with the required recovery window and backups, after reviewing the price and explicitly approving the spend; or
2. Keep the database plan temporary and create secure, encrypted external logical backups with a tested restore into a separate empty PostgreSQL database, using an approved network-access method.

Do not let the Free database reach its expiry date with required data still on it. Export the data before 2027-01-28, or upgrade it before expiry. The 14-day post-expiry grace period is not a backup strategy.

### Encrypted application-data snapshot utility

The repository now includes `create_postgres_snapshot.py`, which exports the five application-owned usage tables consumed by `restore_postgres_snapshot.py`. It does **not** replace a full `pg_dump`: it excludes database roles, grants, server configuration, and objects outside the application usage schema.

The exporter reads all five tables in one PostgreSQL `REPEATABLE READ READ ONLY` transaction, validates the expected table/column set and 64-character pseudonymous identity hashes, then encrypts the snapshot with AES-256-GCM using a Scrypt-derived key. It prompts for the passphrase twice, writes a new mode-0600 file without overwriting an existing file, and creates a SHA-256 sidecar. The database URL is read only from `AI_DUO_BACKUP_DATABASE_URL`; never put it in command arguments, source control, shell history, screenshots, or chat.

On a trusted operator machine with PostgreSQL client/runtime dependencies installed, securely inject `AI_DUO_BACKUP_DATABASE_URL` into the process environment and run:

```bash
python create_postgres_snapshot.py --output ai-duo-chat-usage-backup.aes
```

The utility prints only the source database name, timestamp, per-table row counts, output path, and checksum. Use `restore_postgres_snapshot.py` only with a separate empty target database. The restore utility refuses the source database and non-empty target tables.

#### Staging snapshot evidence — 2026-12-29

A one-off encrypted application-data snapshot was captured from the active Render staging database using one read-only database statement (one consistent MVCC view). It contains:

| Table | Rows |
|---|---:|
| `usage_users` | 1 |
| `usage_user_blocks` | 0 |
| `usage_events` | 3 |
| `usage_denials` | 0 |
| `usage_meta` | 1 |

- Export timestamp: `2026-12-29T15:52:33Z`
- Artifact: `ai-duo-chat-staging-20261229.aes`
- SHA-256: `5ddc2489dec87288a828fbbf76b74155726d3de7fbacb839939b2420b5ab8065`

The initial artifact was re-encrypted after its passphrase had been exposed. The rotated file and checksum are stored in the user's private ChatGPT Library under `/AI Duo Chat Backups/`; the fresh passphrase is stored separately in Supabase Vault (secret name `ai_duo_chat_gate6_backup_passphrase`) in the isolated Gate 6 restore-test project. The owner must copy the passphrase into an independent password manager and download a second backup copy to an independent storage location before relying on this as a complete long-term recovery arrangement. Neither backup nor passphrase is committed to Git.

#### One-time isolated restore acceptance

The CI workflow includes a restore job that runs only on a push to `public-release-preparation` whose commit message contains `[GATE6-RESTORE]`. It is not a deploy job and never targets the Render source database.

Before creating that marked commit, add these temporary repository Actions secrets:
- `GATE6_BACKUP_B64`: Base64 text of the rotated encrypted snapshot.
- `GATE6_BACKUP_PASSPHRASE`: the rotated snapshot passphrase.
- `GATE6_RESTORE_DATABASE_URL`: the isolated Gate 6 Supabase project's shared **Session pooler** connection string, using port 5432 and `sslmode=require`.

The workflow validates the backup SHA-256 and restricts the connection URL to the isolated test project's session-pooler identity. The restore utility still independently rejects the source database and any non-empty target usage table. The passphrase can be supplied through `AI_DUO_RESTORE_PASSPHRASE`; local interactive prompting remains supported.

After the one-time restore result is recorded, delete the temporary repository Actions secrets and rotate the isolated test project's database password. Keep the restored test project isolated; it is not an application backend.

#### Rotated artifact and isolated restore exercise — 2026-12-29

- Snapshot timestamp: `2026-12-29T15:52:33Z` (same consistent source snapshot; re-encrypted, not recaptured).
- Rotated artifact: `ai-duo-chat-staging-20261229-rotated.aes`
- SHA-256: `5c3933eae888429f6564b27e217a17e19989bdbd6b3cea96e1839e1c5d3dfdd5`
- Authenticated local decryption, snapshot-format validation, exact five-table validation, and 64-character identity-hash validation: passed.
- Separate Supabase Free project: `ai-duo-gate6-restore-test` (`elqdqwhxibjlhumsstpg`, `ap-south-1`); project creation quote was $0/month.
- All five usage tables were initialized in the isolated target; source rows were copied via the connected read-only Render query tool and SQL inserts (not by running `restore_postgres_snapshot.py` against the encrypted artifact).
- Source and target row counts matched exactly: users 1, blocks 0, events 3, denials 0, meta 1.
- Per-table PostgreSQL row fingerprints matched for all five tables. Target schema has the expected columns, primary keys, foreign key, 11 indexes, and sequence state; no orphan event rows or malformed user hashes were found.
- The application's schema DDL and `usage_meta` initialization statement were replayed successfully without changing these row counts. This is a SQL-level schema check, **not** a runtime test of the Python `PostgresUsageGuard` class against the restored target.
- Supabase's security advisor reported RLS disabled on all five tables in the target's exposed `public` schema. No RLS remediation was applied. Do not expose client/anon keys or use this temporary project as an application backend until the access model is explicitly secured.

This exercise proves the encrypted artifact can be decrypted and validated locally, and separately proves that live staging usage rows can be copied into an isolated PostgreSQL target with exact row fingerprints. It does **not** yet prove that the repository restore utility can consume the rotated encrypted file and populate the target in one end-to-end run. It also does not replace a full logical backup of database roles, grants, and other database objects.

### Manual PostgreSQL logical backup

Run from a trusted workstation or controlled operator environment with PostgreSQL client tools installed and an approved network path. Do not put the connection URL in shell history, source control, chat, screenshots, or logs. The current Render database URL is stored as a service secret; retrieve it through the Render Dashboard without displaying it.

~~~bash
set +x
umask 077
if [ -z "$SOURCE_DATABASE_URL" ]; then
  echo "Set SOURCE_DATABASE_URL securely in the operator environment." >&2
  exit 1
fi
BACKUP_FILE="ai-duo-chat-usage-$(date -u +%Y%m%dT%H%M%SZ).dump"

pg_dump --format=custom --no-owner --no-acl \
  --file "$BACKUP_FILE" "$SOURCE_DATABASE_URL"

test -s "$BACKUP_FILE"
pg_restore --list "$BACKUP_FILE" >/dev/null
sha256sum "$BACKUP_FILE"
~~~

Encrypt the dump before moving it off the trusted machine. Keep backups outside Git and outside the application container. Limit access to the backup and record its checksum, timestamp, source database identifier, and expected table row counts. Do not delete the source database or its data after a backup command alone; first complete the restore verification below.

### Restore test into a separate empty database

Never run this against the active application database. Create or designate a separate empty staging restore database and set its URL securely.

~~~bash
set +x
if [ -z "$RESTORE_DATABASE_URL" ]; then
  echo "Set RESTORE_DATABASE_URL for a separate empty database." >&2
  exit 1
fi
pg_restore --exit-on-error --no-owner --no-acl \
  --dbname "$RESTORE_DATABASE_URL" "$BACKUP_FILE"
~~~

Then verify that the expected usage schema and row counts are present. Capture source counts before backup and compare them with restored counts:

~~~sql
SELECT 'usage_users' AS table_name, COUNT(*) FROM usage_users
UNION ALL
SELECT 'usage_user_blocks', COUNT(*) FROM usage_user_blocks
UNION ALL
SELECT 'usage_events', COUNT(*) FROM usage_events
UNION ALL
SELECT 'usage_denials', COUNT(*) FROM usage_denials
UNION ALL
SELECT 'usage_meta', COUNT(*) FROM usage_meta;

SELECT COUNT(*) AS malformed_identity_hashes
FROM (
  SELECT user_hash FROM usage_users
  UNION
  SELECT user_hash FROM usage_user_blocks
  UNION
  SELECT user_hash FROM usage_events
  UNION
  SELECT user_hash FROM usage_denials
) AS identities
WHERE user_hash !~ '^[0-9a-f]{64}$';
~~~

Acceptance requires: pg_restore exits successfully; table counts match the source backup inventory; malformed_identity_hashes is zero; a read-only app connection can initialize its usage guard against the restored database; and a test account's usage/suspension state behaves as expected. Do not point the live staging service at the restore database until the owner approves that change.

### SQLite local backup and integrity check

For a single-instance SQLite installation, use SQLite's online backup API or a consistent filesystem snapshot while the app is quiesced. Do not copy a live SQLite database file with a plain file copy. Verify the copy with:

~~~bash
sqlite3 "$BACKUP_SQLITE" 'PRAGMA integrity_check;'
~~~

The result must be exactly ok. Restore only to a separate test path first, then initialize the application guard against that restored copy and compare the usage snapshot. Render Free web-service filesystems are ephemeral; this SQLite procedure applies only when using a supported durable disk on an eligible paid service.

### Gate 6 acceptance evidence still required

- [ ] A real backup of the active staging PostgreSQL database is created outside the service.
- [ ] The backup is encrypted, its checksum is recorded, and it is stored outside Git.
- [ ] The backup is restored into a separate empty PostgreSQL database.
- [ ] Source and restore row counts match and the restored schema passes identity-hash checks.
- [ ] The app can initialize against the restored database in an isolated test.
- [ ] Network access for backup/restore is approved and restricted; no broad database exposure.
- [ ] The active database has a supported backup/recovery plan beyond its Free-plan expiry date.

### CI restore utility test — evidence and limits

Commit `ac8ae44251d4f9ab6b54acf39d0a55d96e5bd1b0` added an encrypted-snapshot restore utility and an integration test. The GitHub Actions checks for that commit passed:

- [Push CI](https://github.com/dkkantharaju/ai-duo-chat-release/actions/runs/52554029237)
- [Pull-request CI](https://github.com/dkkantharaju/ai-duo-chat-release/actions/runs/52554041403)
- [Push secret-history scan](https://github.com/dkkantharaju/ai-duo-chat-release/actions/runs/52554029234)
- [Pull-request secret-history scan](https://github.com/dkkantharaju/ai-duo-chat-release/actions/runs/52554041023)

The restore integration test creates a temporary PostgreSQL database in the GitHub Actions test environment, restores synthetic snapshot data, checks the five usage tables, identifiers and sequence state, verifies refusal against a non-empty target/source, and removes the temporary database. This validates the restore utility's safety and mechanics against synthetic data. It is **not** a backup of the active Render staging database and does **not** prove that a real staging backup can be restored or that real staging row counts and identity hashes survive recovery. Therefore, it does not close any of the real-backup/restore acceptance items above.




## 5. Put a trusted edge in front of Render

### Current staging edge state (verified 2026-12-29)

The Render service configuration for `ai-duo-chat-release-gate3` reports the Render-provided `onrender.com` subdomain as enabled and the service IP allowlist as `0.0.0.0/0` (all IPv4 sources). The retrieved service record does not establish a custom-hostname Cloudflare O2O path, origin-bypass protection, or WAF/rate-limit enforcement. Treat Gate 7 as **not passed**. Do not narrow the allowlist or change domains until a custom-hostname/O2O plan is configured and an owner-approved validation window is available; changing it prematurely could make the staging app unreachable.

For IP-based edge protection, use a custom hostname routed through a trusted proxy/WAF. The existing `onrender.com` hostname alone is not your Cloudflare-controlled zone.

Suggested Cloudflare/Render sequence (see [Render custom-domain instructions](https://render.com/docs/custom-domains), [Render's Cloudflare DNS guide](https://render.com/docs/configure-cloudflare-dns), and [Cloudflare's Render O2O guide](https://developers.cloudflare.com/cloudflare-for-platforms/cloudflare-for-saas/saas-customers/provider-guides/render/)):

1. Add a custom hostname to the Render web service.
2. In Cloudflare DNS, create the proxied CNAME targeting the Render service's `onrender.com` hostname; use the Render/Cloudflare Origin-to-Origin (O2O) path supported for Render.
3. Set Cloudflare SSL/TLS encryption mode to Full and complete Render's domain verification.
4. Test Google sign-in, Streamlit WebSocket connectivity, refresh/reconnect behavior, uploads if used, and normal chat navigation on the custom hostname.
5. After custom-domain traffic is verified through Cloudflare, disable the direct `onrender.com` subdomain in Render so users cannot bypass the edge policy.
6. Start with WAF/security rules in log or monitor mode. Review Security Events and real application traffic before moving a rule to Managed Challenge or Block.
7. Apply narrowly scoped rate-limits to clearly identified abuse paths only. Do not blindly rate-limit all requests or the Streamlit WebSocket path; challenge pages and blocked reconnects can break Streamlit sessions.
8. Avoid enabling broad Bot Fight Mode before a compatibility test. Cloudflare warns that broad bot challenges can affect API or mobile traffic.
9. Confirm that the origin is actually protected against direct bypass. Merely seeing a Cloudflare source address does not authenticate traffic to your zone; use Render's supported O2O configuration and follow Cloudflare's origin-authentication guidance.

Start with [Cloudflare's rate-limiting guidance](https://developers.cloudflare.com/waf/rate-limiting-rules/) and [best practices](https://developers.cloudflare.com/waf/rate-limiting-rules/best-practices/). Cloudflare rate limits are a mitigation layer, not a precise billing or request-count guarantee. IP-based counters can group multiple legitimate users behind one NAT. Tune them using observed traffic, and combine with the application's verified Google identity controls and request counters.

### Turnstile is a separate application integration

Cloudflare Turnstile is not currently integrated into AI Duo Chat. A Turnstile widget must be rendered in the relevant authentication flow and its token must be verified server-side; adding only a browser widget or a Cloudflare page rule would not protect the application's sign-in authorization. See [Cloudflare's form-protection guide](https://developers.cloudflare.com/turnstile/tutorials/login-pages/). The current Streamlit built-in Google OIDC sign-in flow does not expose a simple place to insert this verification, so do not claim Turnstile protection until a dedicated, tested authentication integration exists.

Do not read `st.context.ip_address` or a user-supplied forwarding header as a security identity inside this application. Cloudflare specifically recommends authenticating the Cloudflare-to-origin connection before relying on visitor-IP headers; see [Cloudflare's HTTP header trust guidance](https://developers.cloudflare.com/fundamentals/reference/http-headers/). Only add app-side IP logic after the reverse-proxy trust chain is explicitly designed and verified.

## 6. Hosted acceptance checklist

Run these checks on staging first and record date, commit, app version, and result.

### Authentication and authorization

- [ ] Admin account signs in with a verified Google identity and sees the admin panels.
- [ ] An allowlisted ordinary account can sign in but cannot see admin panels.
- [ ] A non-allowlisted account is rejected in invite-only mode.
- [ ] An unverified or expired identity is rejected.
- [ ] Admin identities are not duplicated in the invite allowlist.
- [ ] Sign-out and account switching clear provider keys, conversation history and admin form input.

### Usage and abuse controls

- [ ] Per-user chat limits deny requests before provider calls.
- [ ] Global chat and provider-call limits work across concurrent sessions.
- [ ] Admin metrics show pseudonymous identifiers only.
- [ ] Repeated denials aggregate and expire as documented.
- [ ] Admin suspend blocks the next session rerun and all new request reservations.
- [ ] Admin restore returns access.
- [ ] Deleting a user's app data removes usage events, denial telemetry and suspension state.

### Provider and privacy checks

- [ ] Valid OpenAI BYOK key works only after deliberate, budget-approved test usage.
- [ ] Valid Gemini BYOK key works only after deliberate, budget-approved test usage.
- [ ] Missing/invalid keys and provider failures do not expose credentials in the UI or logs.
- [ ] Combined assessment makes its additional OpenAI call only when enabled and both answers are complete.
- [ ] Data deletion clears server-side usage metadata and session keys/history; verify the UI does not claim that provider-side records or provider-issued API keys were deleted.

### Persistence and recovery

- [ ] Restart the Render service and confirm counters and suspension state persist.
- [ ] Verify PostgreSQL transactions coordinate requests from more than one app instance.
- [ ] Take a database backup and perform a restore test into a separate staging database.
- [ ] Verify the OAuth cookie secret is unchanged after restart and remains protected.
- [ ] Test loss of database connectivity; the app must fail closed before provider calls.

### Edge and operations

- [ ] Custom hostname routes through Cloudflare O2O and TLS is valid.
- [ ] Direct `onrender.com` route is disabled after custom hostname validation.
- [ ] WAF policies do not disrupt OIDC redirects or Streamlit WebSocket connections.
- [ ] Rate-limit events are reviewed for false positives before enforcing challenges or blocks.
- [ ] An operator can inspect security events, restore a database backup, suspend an account, and contact users through a documented support channel.

## 7. Gate 8 — monitoring, incident response and user support

This is the minimum operator procedure for the restricted beta. It is a runbook, not evidence that monitoring integrations or a staffed support channel are already deployed. **Owner-approved solo-operator model:** one named owner may fulfil the incident-lead and operator roles; a separate backup operator is not a Gate 8 prerequisite. The owner must document the single-operator continuity risk and compensating controls (secure recovery access, credential revocation/rotation, service/account containment, and a recoverable runbook). Gate 8 remains open until the owner rehearses the procedure on staging, records the outcome, and satisfies the support-readiness requirements below.

### Routine monitoring

At the start and end of each operating day, the designated operator should:

1. Check Render service health, recent deploy events, restart history, and application logs for startup failures, repeated exceptions, database connectivity errors, and unexpected restarts.
2. Review the admin usage dashboard for sudden increases in chat turns, provider-call reservations, denials, or unexpected active profiles. Treat the dashboard as app-level usage telemetry only; it is not network, device, bot, or provider-billing monitoring.
3. Review GitHub Actions for the latest branch commit. A successful CI run does not prove hosted runtime health.
4. Check provider account usage and billing directly in the provider consoles. Application request ceilings are not monetary spend caps.
5. Record the review date, operator, branch/commit, observed anomalies, and follow-up owner in the private operations log. Do not copy API keys, OAuth secrets, prompts, responses, raw user emails, or database URLs into the log.

### Incident classification and first response

| Severity | Examples | Initial response |
|---|---|---|
| SEV-1 — security or data exposure | Suspected credential disclosure, unauthorized admin access, cross-user data exposure, database compromise | Restrict access or suspend the affected account/service; preserve relevant metadata; notify the owner immediately; rotate/revoke affected credentials through their provider consoles. |
| SEV-2 — service or integrity failure | Database unavailable, quota controls bypassed, repeated failed sign-ins, data deletion not completing | Keep invite-only access; stop risky changes; capture timestamps and redacted error metadata; investigate before restoring normal access. |
| SEV-3 — limited degradation | One provider unavailable, isolated timeout, UI issue with no evidence of data exposure | Record provider/status/error category, check provider status and quotas, communicate temporary limitation, and avoid repeated paid retries. |

### Incident handling checklist

1. **Declare and assign:** record incident ID, UTC start time, reporter, severity, incident lead, and affected service/commit.
2. **Contain:** keep public registration disabled. For suspected account abuse, use the existing admin suspension control. For suspected provider-key exposure, tell the affected user to revoke the key in the provider console. Do not paste credentials into tickets or chat.
3. **Preserve evidence:** retain only necessary, access-controlled, redacted Render/GitHub metadata and timestamps. Do not export prompts, responses, raw emails, or secrets as routine incident evidence. Restrict access to any database backup.
4. **Diagnose:** compare the event with deployment history, app logs, admin usage telemetry, database health, provider status and provider billing. Distinguish an app failure from provider quota/capacity errors.
5. **Recover safely:** use the last known-good branch/commit and the documented database recovery procedure. Restore databases only into a separate target first; never experiment against the active database. Do not deploy, change production settings, or spend money without owner approval.
6. **Communicate:** use the approved support channel to acknowledge the impact, state known facts and next update time, and avoid promising a recovery time that has not been verified.
7. **Close and learn:** record impact, timeline, root cause, data/credential exposure assessment, recovery evidence, user communication, and preventive action. Rotate any credential suspected of exposure and verify the replacement without disclosing it.

### User support and escalation

Owner-selected support policy for the solo-operator beta: use the first verified identity in `ADMIN_EMAILS` as the support mailbox. The app displays a `mailto:` support link only after Google sign-in and authorization succeed; unauthenticated visitors and unauthorized accounts must not see it. Requests may be submitted 24/7; the owner's target is to acknowledge each report within 24 hours. This is an acknowledgement target, not a promise of continuous live monitoring or guaranteed resolution within 24 hours. A separate backup operator is not required under the owner-approved solo-operator model; the owner must document how access and incident response will be recovered if unavailable. The support route must not ask users to send provider API keys, passwords, OAuth tokens, or private conversation content. Before public preview, verify the deployed authenticated app shows the correct mailbox and send a test report from a separate user mailbox; record receipt and acknowledgement. Until that test succeeds, support readiness is not met and public registration must remain disabled.

### Staging rehearsal record

Complete this record during an owner-approved staging exercise; do not mark it complete from a documentation or CI test alone:

- [ ] Sole operator/incident lead (owner) confirmed; solo-operator risk and continuity controls documented. Backup operator explicitly waived under the owner-approved solo-operator model.
- [ ] The first verified `ADMIN_EMAILS` address is intentionally designated as the support mailbox; the deployed authenticated app displays its mailto link and the 24/7 submission / 24-hour acknowledgement policy only after successful sign-in and authorization.
- [x] A separate test mailbox submitted a support report; owner confirmed receipt and sent an acknowledgement within the target window (owner-reported, 2026-12-30; message details and addresses intentionally omitted).
- [x] Provider failure/no-retry and credential-redaction behavior accepted using the existing automated test evidence, by owner approval on 2026-12-30; no duplicate staging test performed. This satisfies the provider-behavior evidence only, not the full incident-response rehearsal.
- [x] Simulated suspicious account suspended and restored by an authorized admin on staging; owner confirmed both actions worked (owner-reported, 2026-12-30; account identity intentionally omitted).
- [x] Owner reports that redacted incident evidence was captured without secrets or conversation content (2026-12-30); evidence retained privately, not committed to Git.
- [x] Owner reports practising the database recovery response and support-mailbox incident acknowledgement/recovery update (2026-12-30). Outcomes reviewed in the Gate 8 tabletop; no production changes made.
- [x] Owner reviewed and accepted the Gate 8 rehearsal evidence and documented limitations on 2026-12-30. This acceptance does not authorize PR merge, production deployment, or public registration.

## 8. Release gates

Do not call the app ready for unrestricted public launch until all of the following are complete:

- Shared transactional database deployed and tested across app replicas.
- Edge/WAF rate limiting and bot controls deployed and verified without breaking Streamlit.
- Real hosted OIDC and admin authorization verified.
- Hosted BYOK calls tested with explicit owner-approved usage and billing limits.
- Backup/restore, monitoring, incident response, and support procedures tested.
- Public-preview limits and capacity are reviewed against actual infrastructure and provider costs.

A request-count ceiling is not a rupee-denominated spend cap. The app does not yet provide IP/device fingerprinting, botnet detection, automated account suspension, or billing-meter enforcement.
