# Security Policy

## Reporting a vulnerability

Please do not report exploitable vulnerabilities in public issues. Contact the repository maintainer privately through the GitHub profile and include:

- A description of the issue and its potential impact.
- Steps to reproduce, if safe to provide.
- Affected versions or commits.
- Any suggested mitigation.

Do not include live API keys, passwords, personal data, or private conversation content in the report.

## Repository secret scanning

- Git history is scanned with Gitleaks on every branch push, pull request, and weekly scheduled run. The workflow checks out full history, pins the scanner action and scanner version, uses read-only repository permissions, and redacts matched values.
- A scanner finding fails the workflow. Review only the redacted rule, file, line, and commit metadata; never copy matched credential values into issues, logs, or chat.
- The only current historical exception is a malformed, static bearer-token fixture in `tests/test_secret_redaction.py` from commit `c88c285b710be98b3dc45b03756fee39c8124e2f`. The exception is scoped to that exact commit, path, rule, and line in `.gitleaksignore`. The current fixture is explicitly synthetic and annotated inline. Do not broaden this exception to a path, rule, or directory.
- Treat every future finding as untrusted until reviewed. If a real credential is identified, revoke or rotate it with its provider immediately, investigate exposure, and plan any history cleanup separately; a clean current tree does not erase a credential previously exposed in Git history.

## Authentication and authorization

- The hosted beta uses Google OpenID Connect (OIDC) through Streamlit authentication.
- The app requires a verified Google email claim and a non-expired identity token. Authorization then follows the configured access mode: exact server-side `ALLOWED_EMAILS` match in invite-only mode, or verified identity in public-preview mode.
- `ACCESS_MODE` defaults to `invite_only`. Invite-only mode requires 1–50 addresses in `ALLOWED_EMAILS`; `public` mode permits any verified, unexpired Google identity but still requires at least one administrator in `ADMIN_EMAILS`.
- `ADMIN_EMAILS` is a separate, required server-side list of 1–10 identities in every access mode. Admin identities are also allowed to sign in under invite-only mode without being duplicated in `ALLOWED_EMAILS`; only verified identities on this list can see usage and abuse metrics. Do not rely on UI visibility as the only authorization control.
- Public preview mode retains the 50-active-usage-profile cap and existing global/per-user request limits. It is not unrestricted public launch and should not be enabled until shared persistence, monitoring, and operational support are ready.
- Do not put provider API keys or OAuth client secrets in source control.
- OIDC authenticates identity; the application allowlist performs authorization.
- The app clears the active session's conversation history on sign-out and when the signed-in account changes.
- Administrators listed in `ADMIN_EMAILS` can suspend or restore an account through the admin sidebar. The blocked account is stored as an HMAC identity hash with a timestamp; the entered email is not stored. Admin identities are protected from suspension through this UI. Suspension is checked on each app rerun and again inside the transaction that reserves a chat turn or provider call, so an existing session cannot continue making new requests after its next request is processed.
- Google OAuth client secret, Streamlit cookie secret, and allowlist belong in the Render secret file. Provider API keys are supplied by each user through password-type controls; do not configure shared provider keys as service environment variables.
- User-supplied provider keys exist in active Streamlit session memory only. The application does not write them to the usage database, conversation history, or files, and its own logging does not intentionally log key values. Keys pass through the application server to the provider; the hosting operator could access them while a session is active. Users must trust the operator and revoke keys if they suspect exposure.
- Provider API keys are cleared when the user signs out, when the Google identity changes, or when Clear API keys is selected.
- The Privacy and data action transactionally deletes the user's HMAC-keyed usage profile, accepted events, denial telemetry and any suspension marker, clears the current session keys/history, and signs the user out. It does not revoke provider-issued API keys or delete provider-side records or hosting logs; users must revoke API keys in their provider consoles if they suspect compromise.

## Beta request limits and residual risks

- Chat-turn reservations are stored transactionally in SQLite: five per user per minute and 30 per user per UTC day; global caps are 10 per minute and 100 per UTC day.
- Provider-call reservations are tracked separately: per user, OpenAI 10/minute and 60/day, Gemini 5/minute and 30/day; global OpenAI 20/minute and 200/day, Gemini 10/minute and 100/day. A combined assessment uses an additional OpenAI reservation. OpenAI and Gemini response output is capped at 1,200 tokens per call, and combined assessment output at 800 tokens. Incomplete provider responses are treated as failures and are not sent into combined assessment.
- Production must configure exactly one persistent usage backend. For a single instance, set `AI_DUO_USAGE_DB` to a file on mounted durable storage. For multiple replicas, set the secret environment variable `AI_DUO_USAGE_DATABASE_URL` to a managed PostgreSQL connection URL. On Render, the app fails closed if neither is present or if both are configured. PostgreSQL uses a singleton metadata-row lock held for each reservation transaction to serialize quota checks and inserts across replicas. Both backends use the stable Streamlit OAuth cookie secret as an HMAC key; raw email addresses are not stored. Keep that cookie secret stable while retaining the database.
- Accepted usage events and quota-denial events older than 48 hours are deleted. An identity hash is removed after 30 days of inactivity. The database contains keyed usage metadata only, not prompts or responses.
- Quota denials are aggregated per identity, provider, event type and denial reason within rolling 60-second windows. Attempt counts, reason, provider/event type, timestamp and HMAC identity hash are retained. They do not include an email, IP address, user-agent, prompt, response, or API key. An admin-only dashboard summarizes the preceding 24 hours and displays only shortened HMAC prefixes.
- SQLite supports one service instance and concurrent requests through database transactions; it is not a shared multi-replica database. Use the dry-run-first `migrate_usage_sqlite_to_postgres.py` utility and the maintenance-window procedure in [OPERATIONS.md](OPERATIONS.md) before switching backends. The optional PostgreSQL backend supports shared transactional usage records and uses a row lock to serialize concurrent quota reservations across replicas. No automatic SQLite-to-PostgreSQL data migration is provided. Database provisioning, TLS/network policy, backup/restore testing, monitoring, and migration remain deployment responsibilities.
- Request-count limits are not monetary spend caps. Token usage and model prices vary. Configure provider-side spending controls where available and monitor actual usage; do not rely on usage alerts as hard caps.
- Each user's OpenAI and Gemini calls authenticate with that user's own key and are billed to the account associated with that key. Provider quotas and billing are not shared through service-level credentials.
- The admin metrics panel is a basic rate-limit/usage monitor; PostgreSQL does not add IP/device detection, botnet detection, stolen-identity detection, or abuse monitoring outside app request counters. Administrator-managed suspension is a manual account control, not automated threat detection. [Streamlit documents](https://docs.streamlit.io/develop/api-reference/caching-and-state/st.context) `st.context.ip_address` as unsuitable for security measures because it can be spoofed; do not use it as an enforcement identity. Do not trust client-supplied `X-Forwarded-For` values: [the header's security guidance](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/X-Forwarded-For#security_and_privacy_concerns) requires a reverse proxy to set the canonical client address and strip/overwrite client copies before an app can use that signal. Configure edge rate limits and a bot challenge/WAF at a trusted proxy before public registration. There is no persistent conversation database, export, federated Google-account deactivation, or advanced security-operations system. Users can delete their app-side HMAC-keyed usage profile/events and active session, but Google identity management and provider-side data retention remain outside this application. Conversation history is held in Streamlit session state; hosting and provider systems have their own data handling and retention practices.
- This is a restricted beta, not an unrestricted public multi-user deployment.

## Provider calls and data handling

- Gemini currently defaults to `gemini-3.5-flash-lite` and makes one API attempt per submitted message. Automatic retries are disabled. HTTP 429 quota errors, HTTP 503 service errors, and timeouts are surfaced distinctly.
- The application makes each configured provider call independently using the API key entered for that provider. OpenAI API billing and Gemini project quotas are separate; a consumer ChatGPT or Google AI subscription does not automatically fund developer API usage.
- When combined assessment is enabled, the question and both provider responses (including Gemini's response) are sent to OpenAI for comparison. This is an additional API request and may incur a charge.
- Do not submit credentials, confidential information, or personal data unless authorized to share it with the configured providers and hosting service.
- Avoid exposing raw provider exceptions, credentials, prompts, or private conversation data in logs.

## Public deployment warning

Do not open the hosted application to unrestricted registration or use until durable per-user rate limiting is operational on shared infrastructure, abuse monitoring, a documented account-support process, and verified hosting/provider data-retention controls exist. The current allowlisted beta is intentionally limited to a small trusted group.
