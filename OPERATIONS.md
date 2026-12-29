# AI Duo Chat — deployment and operations runbook

This runbook is for the restricted hosted beta. It is not approval to deploy, enable public registration, or spend money on infrastructure. Complete the steps in a staging service first; make production changes only after the repository owner approves them.

## 1. Current safe state

- Repository: private `dkkantharaju/ai-duo-chat-release`.
- Release branch: `public-release-preparation`.
- PR #1 must remain unmerged until explicitly approved.
- `ACCESS_MODE` defaults to `invite_only`; keep it set to `invite_only`.
- The Render service currently has no verified new admin or database configuration recorded in this repository.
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

## 4. Put a trusted edge in front of Render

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

## 5. Hosted acceptance checklist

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

## 6. Release gates

Do not call the app ready for unrestricted public launch until all of the following are complete:

- Shared transactional database deployed and tested across app replicas.
- Edge/WAF rate limiting and bot controls deployed and verified without breaking Streamlit.
- Real hosted OIDC and admin authorization verified.
- Hosted BYOK calls tested with explicit owner-approved usage and billing limits.
- Backup/restore, monitoring, incident response, and support procedures tested.
- Public-preview limits and capacity are reviewed against actual infrastructure and provider costs.

A request-count ceiling is not a rupee-denominated spend cap. The app does not yet provide IP/device fingerprinting, botnet detection, automated account suspension, or billing-meter enforcement.
