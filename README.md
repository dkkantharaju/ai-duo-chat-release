# AI Duo Chat

AI Duo Chat is a Streamlit application that sends a question to OpenAI and Google Gemini independently, shows each provider's live status and response, and optionally asks OpenAI to compare the answers.

## Features

- Independent OpenAI and Gemini responses, each with its own live Thinking, Completed, Failed, Timed out, or Not configured status.
- One Gemini API attempt per submitted message; automatic retries are disabled to avoid consuming additional quota.
- Optional combined assessment that identifies agreements, disagreements, omissions, and possible inaccuracies.
- Configurable model identifiers.
- Conversation history held in the active Streamlit session, with a bounded recent history.
- Google sign-in using OpenID Connect (OIDC), with invite-only access by default and a separately configurable, limited public-preview mode.
- Per-user and overall request-count limits, admin-only pseudonymous abuse monitoring, and administrator-managed account suspension.
- BYOK provider authentication: each user supplies their own OpenAI and/or Gemini API key.

## Requirements

- Python 3.11 or newer.
- Your own OpenAI API key with access to a Responses API model for ChatGPT responses.
- Your own Google Gemini API key with access to a supported Gemini model for Gemini responses.
- A Google OAuth/OIDC web client for sign-in.

Provider access, model availability, quotas, and pricing are controlled by the providers and may change. AI Duo Chat uses BYOK: each user enters their own OpenAI and/or Gemini API key in password fields. Each provider bills the account associated with the entered key; the app does not use shared service-level provider keys. Consumer ChatGPT and Google AI subscriptions do not automatically include developer API usage. The current default models are gpt-6-luna for OpenAI and gemini-3.5-flash-lite for Gemini; both model identifiers can be changed in the sidebar. Each provider is called independently. The Gemini SDK and application make one API attempt per submitted message; transient HTTP 503 errors are reported but not retried. The combined assessment sends the user's question and both assistants' responses (including Gemini's response) to OpenAI for comparison. It makes an additional OpenAI API request and may incur additional charges. API usage is billed by the providers according to account usage, model, and pricing.

## Run locally

1. Create and activate a Python virtual environment.
2. Install dependencies:

   ```bash
   python -m pip install -r requirements.txt
   ```

3. Create `.streamlit/secrets.toml`. Keep it out of Git:

   ```toml
   ALLOWED_EMAILS = ["your-google-account@example.com"]
   ADMIN_EMAILS = ["your-admin-google-account@example.com"]
   ACCESS_MODE = "invite_only"

   [auth]
   redirect_uri = "http://localhost:8501/oauth2callback"
   cookie_secret = "replace-with-a-random-secret-at-least-32-characters-long"
   client_id = "your-google-oauth-client-id"
   client_secret = "your-google-oauth-client-secret"
   server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
   ```

   Do not put provider API keys in local secrets or environment variables. Enter your own key(s) in the app's password fields after signing in.

4. Register the exact local redirect URI with your Google OAuth client.
5. Start the application:

   ```bash
   streamlit run app.py
   ```

The application fails closed unless OIDC settings, a valid access mode, and 1–10 `ADMIN_EMAILS` are configured. `ACCESS_MODE` defaults to `invite_only`; this mode requires 1–50 exact approved addresses in `ALLOWED_EMAILS`. Admin identities are also allowed to sign in without being duplicated in `ALLOWED_EMAILS`. `ADMIN_EMAILS` is a separate server-side list of verified Google identities that can see the admin monitoring panel. The app requires Google's `email_verified` claim and a valid, unexpired identity token. To prepare a limited public preview, set `ACCESS_MODE=public`; this bypasses the invite allowlist but still requires verified Google sign-in, at least one `ADMIN_EMAILS` entry, and the existing 50-active-user ceiling and global request limits. Public mode is not unrestricted public launch and must remain off until the remaining controls are validated.

## Stage 1: invite-only hosted beta

The hosted app is designed to be reachable by URL but usable only by approved Google accounts. On Render:

1. Create a Google OAuth client for a Web application.
2. Register `https://ai-duo-chat.onrender.com/oauth2callback` as an authorized redirect URI.
3. Add a Render Secret File named `secrets.toml` containing `ALLOWED_EMAILS`, `ADMIN_EMAILS`, `ACCESS_MODE = "invite_only"`, and the `[auth]` settings shown above, using the real OAuth client values and a strong random cookie secret. `ADMIN_EMAILS` is mandatory even while access remains invite-only.
4. Set the Render start command to `bash render_start.sh`. The script copies the secret file from Render's secret-file mount into Streamlit's ignored `.streamlit/secrets.toml` path at startup.
5. Do not configure shared `OPENAI_API_KEY` or `GEMINI_API_KEY` service environment variables. Each signed-in user enters their own provider key in the app; usage is billed to that user's provider account.
6. For the single-instance SQLite deployment, attach durable storage to the Render service, mounted at `/var/data`, and set `AI_DUO_USAGE_DB=/var/data/usage.sqlite3`. Never place the SQLite database on the ephemeral container filesystem.
7. For the single-instance beta, keep the service to one running instance with SQLite. For a multi-instance deployment, provision a managed PostgreSQL database and set the secret environment variable `AI_DUO_USAGE_DATABASE_URL` to its PostgreSQL connection URL. Do not set both `AI_DUO_USAGE_DB` and `AI_DUO_USAGE_DATABASE_URL`; the app fails closed if both are present. The PostgreSQL backend serializes quota reservations through a transaction-scoped lock shared by every app replica. Keep the existing SQLite disk mounted until you have deliberately migrated any existing usage data. Use the dry-run-first [migration utility](migrate_usage_sqlite_to_postgres.py) and follow [OPERATIONS.md](OPERATIONS.md); it refuses to overwrite a populated PostgreSQL usage database.

Usage limits and quota-denial events are stored transactionally in SQLite at `AI_DUO_USAGE_DB` or in shared PostgreSQL at `AI_DUO_USAGE_DATABASE_URL`. Defaults are five chat turns per user per minute and 30 per user per UTC day, plus global caps of 10 turns per minute and 100 per UTC day. When an administrator listed in `ADMIN_EMAILS` signs in, the sidebar shows 24-hour active-user, chat-turn, provider-call and denial metrics plus pseudonymous per-user activity and denial reasons. A separate administrator control can suspend or restore a Google account by email; storage uses its HMAC identity hash and never stores the email. Administrator identities cannot be suspended through this control. The dashboard's pseudonymous metrics do not reveal raw user email addresses. Denial events are aggregated per user, provider, event type and denial reason within a rolling 60-second window to reduce database write volume. Their attempt counts are retained for up to 48 hours and are deleted with the user's usage record. Provider-call ceilings are enforced separately: per user, OpenAI 10/minute and 60/day, Gemini 5/minute and 30/day; globally, OpenAI 20/minute and 200/day, Gemini 10/minute and 100/day. A combined assessment consumes an additional OpenAI provider-call reservation. OpenAI and Gemini responses are each capped at 1,200 generated tokens; the combined assessment is capped at 800 generated tokens. A result marked incomplete by a provider is not counted as a completed answer and is excluded from combined assessment. Identity records use an HMAC of the normalized email address keyed by the stable Streamlit OAuth cookie secret; the raw email is not stored in the usage database. Usage events and aggregated denial telemetry are purged after 48 hours when a usage reservation or admin usage snapshot runs. Inactive usage profiles and their events are purged after 30 days of inactivity on those same maintenance paths. Account-suspension markers are retained separately until an administrator restores the account or the user deletes app data; they contain only the keyed HMAC identity, not the email address. Conversation history and provider keys remain session-only and are not stored in this database. Keep the cookie secret unchanged while retaining the database.

These request-count ceilings are durable usage safeguards, **not a rupee or dollar spend cap**. Token usage and model pricing vary, and a request-count limit cannot guarantee a maximum bill. Configure provider-account spending controls where available, monitor actual usage, and keep the invite-only allowlist small. Do not treat billing alerts as hard spending limits. SQLite is for one service instance. The optional PostgreSQL backend is intended for multiple replicas and serializes reservation transactions across them. PostgreSQL setup, network access, backups, monitoring, and a deliberate migration plan remain operator responsibilities.

An OpenAI API account with no available credits will continue to return a provider error; no credits are purchased or billing settings changed by this project. Gemini quota and billing are separate. A consumer ChatGPT or Google AI subscription does not fund the corresponding developer API.

## Support

After successful Google sign-in and authorization, the app displays a support email link using the first verified address in the server-side `ADMIN_EMAILS` setting. Unauthenticated visitors and unauthorized accounts do not see the link. Support requests may be submitted 24/7; the sole operator targets an initial acknowledgement within 24 hours. This is not continuous live monitoring or a guaranteed resolution time. Do not send provider API keys, passwords, OAuth tokens, or private conversation content by email.

## Data and privacy

Questions and bounded prior conversation context are sent to each configured provider independently to generate its response. If combined assessment is enabled, the question and both providers' responses are also sent to OpenAI; this includes sharing Gemini's response with OpenAI. Review the applicable provider privacy terms and data controls before use.

The app keeps recent conversation records in Streamlit session state only and does not provide a persistent conversation database or export. User-supplied provider API keys are held only in active Streamlit session memory; the app code does not write them to the usage database, chat history, or files. Keys pass through the hosted app server to the provider, so the hosting operator could access them while a session is active. Users can clear keys, or delete their app usage record and current session through Privacy and data; this clears local session keys/history and the HMAC-keyed usage profile, events, denial telemetry and any suspension marker, then signs the user out. It does not revoke keys with OpenAI or Google or erase provider-side/hosting logs. Hosting infrastructure and its operators may have their own logging and retention behavior.

Do not submit passwords, access tokens, confidential business information, personal data, or other sensitive information unless you are authorized to share it with the configured providers and hosting service.

## Current limitations

- Invite-only mode is the default. Public preview mode is a controlled test mode for up to 50 active usage profiles, not unrestricted launch. The Google allowlist is not a complete production identity-management or account-administration system.
- The admin dashboard is available only to verified identities in `ADMIN_EMAILS` and displays pseudonymous usage/denial metrics. PostgreSQL provides shared request-counter coordination and manual suspension state, not IP/device anomaly detection, bot detection, or automated response to suspicious traffic. Do not rely on `st.context.ip_address` or a client-supplied `X-Forwarded-For` value for security decisions; configure rate limiting and bot challenges at a trusted edge proxy/WAF that overwrites or strips client-supplied forwarding headers.
- SQLite usage counters are durable only when `AI_DUO_USAGE_DB` points to mounted persistent storage and must remain single-instance. The optional PostgreSQL backend uses `AI_DUO_USAGE_DATABASE_URL` for shared transactional counters across replicas. No automatic SQLite-to-PostgreSQL migration is provided. Streamlit login/session state remains session-based.
- Each user supplies their own provider API key and is responsible for its provider billing, quota, key security, and revocation. The application does not use a shared provider API key.
- There is no app-managed currency-denominated limit, IP/device anomaly detection, persistent chat storage, chat export, or federated Google-account deactivation. Users can delete their app-side usage record and current session from Privacy and data; Google sign-in itself remains managed by Google.
- Default model IDs (`gpt-6-luna` and `gemini-3.5-flash-lite`) are configurable and must be checked against current provider availability and account access. A provider can return quota errors (HTTP 429), transient capacity errors (HTTP 503), or timeouts; the app does not retry Gemini requests automatically.
- The project is experimental and is not a substitute for independent verification of AI-generated answers.

> **Pillow security pin:** As of 2026-12-28, the GitHub advisory for CVE-2026-137940 lists no patched PyPI version (13.0.0 remains affected). The dependency is pinned to the immutable upstream Pillow commit f1d7ae17507a9131ee5f7599dd045a6ef4d40e08, which contains the upstream fix. This is a source-build pin, not an official PyPI release. CI's dependency audit passes with the current pin. Replace it with a verified fixed official PyPI release once published. Re-check the advisory before release.

## Development

See [OPERATIONS.md](OPERATIONS.md) for the hosted beta deployment, SQLite-to-PostgreSQL migration, edge-security and acceptance runbook; [CONTRIBUTING.md](CONTRIBUTING.md) for development guidance; and [SECURITY.md](SECURITY.md) for vulnerability reporting.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.

## Source publication

Application source publication and unrestricted public hosting are separate release decisions. This project is intended to be reviewed and published from a deliberately curated source snapshot. Do not publish deployment secrets, user data, private logs, or development history that is not part of the approved release.