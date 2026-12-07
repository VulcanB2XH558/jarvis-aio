# ChatGPT Subscription — experimental development build

**Do not deploy this branch on a production home, or enable automatic device control, until the offline tests and a live sign-in/inference smoke test have passed.** This is a preview integration for a self-hosted, single-account JARVIS installation, not an official JARVIS release.

## What it does

The separate `chatgpt_subscription` provider uses the official Sign in with ChatGPT open-source OAuth flow. It uses the user's eligible ChatGPT plan allowance, not the metered OpenAI API-key account. ChatGPT allowance and model availability are controlled by OpenAI; no entitlement or unlimited usage is guaranteed. It does not access ChatGPT conversation history or memory.

References: [OpenAI overview](https://developers.openai.com/siwc/token-sharing-open-source), [self-hosted VMs](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms), [preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).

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

The CLI is Linux-only for now; it relies on POSIX file permissions and file locking. Windows-native login and a browser-based HA sign-in button have not been implemented. A Linux VM with a local browser may be used for the setup helper.

## Recovery and disconnect

Missing or invalid session credentials should fail instead of silently moving to paid API billing in the provider factory. Jarvis's other separately configured providers and automatic routing remain separate, and may incur their own costs. On quota or connection errors, do not automatically retry or switch to paid OpenAI API usage. If reauthorization is needed, stop/reconfigure the provider and repeat setup. Disconnect JARVIS in ChatGPT account settings; the helper has an experimental `sign-out` command which attempts remote revocation and clears local tokens even if that request fails. The local record retains only the registration identity and host mapping, so a later sign-in can reuse the client ID. If revocation cannot be confirmed, disconnect in ChatGPT settings. Never expose a token in a bug report.

## Known limitations

- Only an imported single-account session, no native dashboard OAuth flow or account switcher.
- No verified live OAuth, refresh, model availability or inference yet.
- The provider adapter uses streamed Responses with store disabled, full message history, and namespaced local function tools. Temperature and output-token caps are not supported by the preview endpoint and are deliberately omitted. Token telemetry may show unknown dollar estimates.
- Vision is not advertised by the provider until model-specific testing; background roles, autonomous tools and dashboard-specific UI remain unvalidated.
- English setup strings only. The dashboard's provider lists and other provider-specific code may need further integration.
- Credentials are protected on disk by file permissions, not encrypted at rest by this helper. Restrict access to the HA host and backups.

## Tests

From the repository root with the existing test dependencies and httpx installed:

```sh
python -m pytest -q tests/test_chatgpt_subscription.py
```

Run the repository's full offline suite before promotion. Confirm expired/missing credentials, permission denial, quota exhaustion, invalid or partial tool calls, refresh rotation and all existing providers' regression tests. Live test must use your own explicit consent; no credentials are required for offline tests.
