# Security Policy

## Reporting a vulnerability

Please do not report exploitable vulnerabilities in public issues. Contact the repository maintainer privately through the GitHub profile and include:

- A description of the issue and its potential impact.
- Steps to reproduce, if safe to provide.
- Affected versions or commits.
- Any suggested mitigation.

Do not include live API keys, passwords, personal data, or private conversation content in the report.

## Authentication and authorization

- The hosted beta uses Google OpenID Connect (OIDC) through Streamlit authentication.
- The app requires a verified Google email claim, a non-expired identity token, and an exact match against the server-side `ALLOWED_EMAILS` allowlist.
- The allowlist must contain between 1 and 50 email addresses. Do not put provider API keys or OAuth client secrets in source control.
- OIDC authenticates identity; the application allowlist performs authorization.
- The app clears the active session's conversation history on sign-out and when the signed-in account changes.
- Google OAuth client secret, Streamlit cookie secret, and allowlist belong in the Render secret file. Provider API keys belong in Render environment variables or another approved secret manager.

## Beta request limits and residual risks

- Each allowed identity is limited to five chat turns per minute and 30 per UTC day within one running Python process.
- The entire app process is additionally limited to 10 chat turns per minute and 100 per UTC day.
- A turn can trigger two provider calls, or three when combined assessment is enabled. These request-count limits are not monetary spend caps.
- Both per-user and overall counters are in memory. They reset when the process restarts and do not coordinate multiple processes or replicas. Keep the beta on one process and do not scale it until a durable external store is implemented.
- Provider credentials remain service-level credentials. Every approved beta user shares the configured provider quotas and billing account.
- There is no persistent conversation database, export, account deletion workflow, or abuse-monitoring dashboard. Conversation history is held in Streamlit session state, but hosting and provider systems have their own data handling and retention practices.
- This is a restricted beta, not an unrestricted public multi-user deployment.

## Provider calls and data handling

- Gemini currently defaults to `gemini-3.5-flash-lite` and makes one API attempt per submitted message. Automatic retries are disabled. HTTP 429 quota errors, HTTP 503 service errors, and timeouts are surfaced distinctly.
- The application makes each configured provider call independently. OpenAI API credits and Gemini project quotas are separate; a consumer ChatGPT or Google AI subscription does not fund provider API use.
- When combined assessment is enabled, the question and both provider responses (including Gemini's response) are sent to OpenAI for comparison. This is an additional API request and may incur a charge.
- Do not submit credentials, confidential information, or personal data unless authorized to share it with the configured providers and hosting service.
- Avoid exposing raw provider exceptions, credentials, prompts, or private conversation data in logs.

## Public deployment warning

Do not open the hosted application to unrestricted registration or use until durable per-user rate limiting, durable provider-spend controls, abuse monitoring, an account-management process, and a documented data-retention/deletion policy exist. The current allowlisted beta is intentionally limited to a small trusted group.
