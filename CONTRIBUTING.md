# Contributing

Thanks for your interest in improving AI Duo Chat.

## Before opening a pull request

1. Open an issue describing the bug or proposed change when practical.
2. Keep changes focused and explain the user-visible impact.
3. Add or update tests for changed behavior.
4. Never include API keys, credentials, private prompts, or real user conversations in commits, tests, screenshots, or logs.
5. Do not make live provider API calls in automated tests. Mock provider clients instead.
6. Document any new provider permissions, data handling, or potential API costs.

## Local checks

- Install dependencies from `requirements.txt`.
- Run `python -m compileall -q .`.
- Run `python -m pytest` when tests are available.

## Pull requests

Include a concise summary, test results, screenshots for UI changes when useful, and any known limitations. Do not claim tests passed unless they were actually run.
