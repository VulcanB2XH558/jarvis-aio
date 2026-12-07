# HTTPS pairing (beta.5)

This is a desktop-helper-assisted sign-in from the Home Assistant setup wizard or JARVIS dashboard. OpenAI's current [open-source plan usage flow](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms) requires a browser-local loopback callback. Native browser-only mobile sign-in is **not** implemented. You can initiate setup or reauthorization from a phone and use a Windows, macOS or Linux desktop for the OAuth callback.

## Requirements

- Install the beta.5 code, restart HA once to load the new code, and open Home Assistant as an administrator over your trusted HTTPS address.
- Configure a valid Home Assistant HTTPS URL with a trusted certificate. If behind a reverse proxy, use HA's documented trusted proxy configuration; the endpoint rejects HTTP. Do not bypass certificate verification or expose SSH to the internet for this method.
- Download or clone this repository's beta.5 source on your desktop. Python 3.12+, a local browser and the following dependencies are needed. No SSH, HA bearer token, API key, or HA Core stop is needed for pairing.

Windows PowerShell:

```powershell
py -3.12 -m venv .venv-siwc
.\.venv-siwc\Scripts\python.exe -m pip install httpx "PyJWT[crypto]"
.\.venv-siwc\Scripts\python.exe scripts\chatgpt_pair.py
```

macOS or Linux:

```bash
python3 -m venv .venv-siwc
.venv-siwc/bin/python -m pip install httpx "PyJWT[crypto]"
.venv-siwc/bin/python scripts/chatgpt_pair.py
```

Choose ChatGPT Subscription during initial setup, or open JARVIS → Settings → Voice & Audio → AI Models → ChatGPT account → Connect / Reauthorise. Copy the displayed HTTPS address and short-lived pairing code into the helper's interactive prompts. Verify the HTTPS address is your own HA instance; do not share the code. The helper opens official OpenAI sign-in locally, transfers the validated session over HTTPS, and the HA backend verifies the signed identity, discovers eligible models and runs one fixed inference request (no household information or tools). The fixed request counts toward the local request ceiling and your ChatGPT allowance. Turn off extra credit spending in ChatGPT usage settings if required.

After success, submit the setup form or refresh the dashboard status. The admin account card can generate a new code, cancel pairing, inspect local credential status and expiry, or disconnect. Disconnect attempts remote revocation and clears local tokens; where remote revocation is unconfirmed, disconnect the app in ChatGPT settings.

Pairing codes expire after 10 minutes, can be claimed once and completed once, and are held only in the server process and the administrator's setup UI. Only registration identity (no existing OAuth tokens) is returned to the desktop helper. Incoming credentials are validated before atomic replacement, and runtime session operations share a lock; if a token refresh or other session change occurs during sign-in, import is refused and a new pairing is required. Reauthorization targets the existing account registration, not an account switch. OAuth issuance can independently invalidate a previous session; a failed transfer cannot guarantee old credentials still work. The local request ledger is not reset.

If your HTTPS address or proxy cannot support the endpoint, retain the existing SSH setup method below. This prerelease requires live HA setup and reverse-proxy validation. Do not install it on production without a verified backup.

---

# ChatGPT Subscription — experimental development build

**Do not deploy this branch on a production home, or enable automatic device control, until the offline tests and a live sign-in/inference smoke test have passed.** This is a preview integration for a self-hosted, single-account JARVIS installation, not an official JARVIS release.

## What it does

The separate `chatgpt_subscription` provider uses the official Sign in with ChatGPT open-source OAuth flow. It uses the user's eligible ChatGPT plan allowance, not the metered OpenAI API-key account. ChatGPT allowance and model availability are controlled by OpenAI; no entitlement or unlimited usage is guaranteed. It does not access ChatGPT conversation history or memory.

References: [OpenAI overview](https://developers.openai.com/siwc/token-sharing-open-source), [self-hosted VMs](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms), [preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).

## Standalone Windows smoke test (no Home Assistant)

From the development branch repository root, with the virtual environment and dependencies installed as described below:

```powershell
git pull --ff-only
.\.venv-siwc\Scripts\python.exe scripts\chatgpt_windows_setup.py --standalone
```

Review ChatGPT Settings > Usage and disable app credit spending if you do not want paid credits used. Confirm the prompt, then authorize the agent in the official OpenAI browser page. The test validates the OAuth identity and permission, lists the account models, and sends one fixed text-only request to the public Responses API. Successful inference prints JARVIS_OK and a model and latency report. No SSH connection or Home Assistant changes occur. Tokens remain in memory, and the helper attempts to revoke the temporary session before exit. It retains only the non-secret host/account registration identifiers under your local application data directory for reauthorization. If revocation is unconfirmed, disconnect the test agent in ChatGPT settings. Never share callback URLs or credentials. A successful immediate test does not prove long-term refresh behavior.

## Standalone capability benchmark (no Home Assistant)

From the development branch repository root, run:

```powershell
git pull --ff-only
.\.venv-siwc\Scripts\python.exe scripts\chatgpt_benchmark.py
```

The benchmark opens OpenAI sign-in, reuses the local test registration, and asks for confirmation before live inference. It discovers models from your account, then attempts one real refresh-token grant and validates token rotation plus one post-refresh inference. Early refresh may be rejected by the server; if so, the suite stops without retrying. This is a forced local expiry test, not proof of unattended operation over days.

For each eligible model the benchmark runs up to seven inference requests: classification, safety-constrained reasoning, two-turn history replay, a real read-only function call against a fake temperature sensor with a randomized tool result, and a synthetic PNG color/shape recognition task. Eight models require up to 57 inference requests in total, including post-refresh validation. Use a smaller set first if allowance is limited:

```powershell
.\.venv-siwc\Scripts\python.exe scripts\chatgpt_benchmark.py --model gpt-6.2-sol --model gpt-6.2-astra
```

Only use model slugs currently returned by your account. Default cap is eight models; requests are sequential. The suite stops on account permission, quota and recognized transport failures, and records partial results. No automatic paid API fallback, real devices, household data, or camera photos are involved. Disable extra credit spending in ChatGPT usage settings if desired.

Reports are saved to `benchmark-results` as JSON and CSV; only model IDs, test outcomes, timings, reported token counts and sanitized errors are included. No OAuth credentials are stored in reports. The helper attempts to revoke the temporary session. Recommendations are preliminary: each role requires the corresponding tests to pass, then uses average completed request latency as a tiebreaker. These simple synthetic tests cannot establish broad reasoning quality, real camera performance, safety of autonomous operation, or actual HA runtime compatibility.

## Windows quick start (experimental)

Download or clone this development branch onto your Windows PC, extract it if necessary, and open PowerShell in the repository root. Python 3.12+ and Windows OpenSSH Client must be available. Enable SSH on your test Home Assistant installation using the supported Terminal & SSH add-on or your own trusted SSH server; it must expose the real HA /config directory and use the same file owner as the HA runtime. Check the host key against your server before accepting it. Do not expose SSH to the Internet.

Stop the HA Core/runtime (leave the SSH add-on running). Keep it stopped until transfer completes, especially when reauthorizing an existing session. Do not use a live production instance.

```powershell
py -3 -m venv .venv-siwc
.\.venv-siwc\Scripts\python.exe -m pip install httpx "PyJWT[crypto]"
.\.venv-siwc\Scripts\python.exe scripts\chatgpt_windows_setup.py root@homeassistant.local --port 22
```

Replace the SSH destination and port with your actual server settings. SSH may prompt for authentication. The helper prepares the server host ID, opens your local browser for official OAuth, and transfers the validated credentials over SSH. No plaintext token file is written on your Windows PC. Never enter ChatGPT credentials anywhere except OpenAI's sign-in page, and never paste a token into the assistant chat or an issue. The helper aborts if the remote session or host file changes during authorization.

Restart HA Core and open **JARVIS → Settings → AI Models**. Confirm the subscription session appears, then select **TEST CONNECTION** and explicitly approve the single fixed prompt. This sends no household data and exposes no tools. A pass includes the actual model slug and latency in milliseconds. A failure does not switch to API-key billing. If the test passes, choose the subscription provider for Main Agent and an eligible model; keep Observer, camera analysis and autonomous controls disabled during the first trial. You can also test from a Linux helper with the `smoke-test --directory ...` command.

This test has to be initiated from your authorized test instance. GitHub Actions runs only mocked tests, and cannot access your ChatGPT plan.

## Test setup (Linux; browser-local sign-in)

Use a separate, disposable Home Assistant test instance. Disable Observer, camera analysis, background briefings, automations and autonomous device actions for the first trial. Use a synthetic test home, not personal camera footage or sensitive household data.

1. Check out the development branch. On the HA host, create the protected session directory `/config/.storage/jarvis_chatgpt` (mode 0700, owned by the HA runtime user). The path must be inside HA's actual config directory. On another Linux environment you can use a private directory of your choosing for the setup helper.
2. Install helper dependencies in a Python virtual environment: `python -m pip install httpx "PyJWT[crypto]"`. Do not install arbitrary dependencies into the running HA environment.
3. On the HA host, run `python custom_components/jarvis/chatgpt_subscription.py init-host --directory /config/.storage/jarvis_chatgpt` using a copy of the helper and dependencies in a separate environment. Alternatively create the intended HA host directory on the browser-local machine and transfer its host ID as part of the same installation before its first inference. Do not reuse a host ID for different HA installations.
4. On a Linux desktop with a browser, make a private staging directory (mode 0700). Securely copy the HA host's `host.json` there, retaining permissions 0600. This staging directory represents the HA host, not a second active agent.
5. Run `python custom_components/jarvis/chatgpt_subscription.py sign-in --directory /path/to/staging`. Use the browser's official OpenAI authorization page. Consent to the plan permission only if you want JARVIS to use it. On reauthorization, copy the selected host's current registration/session to staging while the HA provider is stopped so the same issued client ID is reused.
6. After successful authorization, transfer `active.json` using a trusted encrypted channel to the same protected directory on HA; set ownership to the HA runtime user and mode 0600. Keep `host.json` with it. Do not commit, share, email, paste into ChatGPT, expose through a public URL, or put these credentials in JARVIS settings. Delete the staging copy after transfer; only HA may refresh the session once transferred. Exclude the session from unencrypted backups.
7. In Home Assistant, choose **JARVIS → Add a Provider → ChatGPT Subscription (experimental)** (or **Configure → LLM** for an existing test installation). Submit the form to validate the imported session and retrieve available models. Select the provider and one of the discovered model slugs under Finish Setup / Core. Reload the integration if necessary.
8. Try a text-only query without tools. Next try a harmless read-only tool (for example checking a synthetic light's state). Do not test device actuation until function calls, errors and JARVIS's permission gates have been independently validated.

The direct file-based runtime CLI relies on POSIX permissions and locking. Windows users can use the separate SSH helper above. The Windows browser and real SSH transfer still need a live test.

## Recovery and disconnect

Missing or invalid session credentials should fail instead of silently moving to paid API billing in the provider factory. Jarvis's other separately configured providers and automatic routing remain separate, and may incur their own costs. On quota or connection errors, do not automatically retry or switch to paid OpenAI API usage. If reauthorization is needed, stop/reconfigure the provider and repeat setup. Disconnect JARVIS in ChatGPT account settings; the helper has an experimental `sign-out` command which attempts remote revocation and clears local tokens even if that request fails. The local record retains only the registration identity and host mapping, so a later sign-in can reuse the client ID. If revocation cannot be confirmed, disconnect in ChatGPT settings. Never expose a token in a bug report.

## Known limitations

- Only an imported single-account session, no native dashboard OAuth flow or account switcher.
- No verified live OAuth, refresh, model availability or inference yet. The HUD connection test is the first live validation step.
- The provider adapter uses streamed Responses with store disabled, full message history, and namespaced local function tools. Temperature and output-token caps are not supported by the preview endpoint and are deliberately omitted. Token telemetry may show unknown dollar estimates.
- Vision is not advertised by the provider until model-specific testing. Background roles and autonomous tools remain unvalidated. The HUD includes text provider selection, setup status and an admin-only connection test.
- English setup strings only. Dashboard rendering in a real HA instance and other provider-specific code still require full regression testing.
- Credentials are protected on disk by file permissions, not encrypted at rest by this helper. Restrict access to the HA host and backups.

## Tests

From the repository root with the existing test dependencies and httpx installed:

```sh
python -m pytest -q tests/test_chatgpt_subscription.py
```

Run the repository's full offline suite before promotion. Confirm expired/missing credentials, permission denial, quota exhaustion, invalid or partial tool calls, refresh rotation and all existing providers' regression tests. Live test must use your own explicit consent; no credentials are required for offline tests.
