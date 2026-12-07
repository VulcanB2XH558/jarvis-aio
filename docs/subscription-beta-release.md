# JARVIS ChatGPT Subscription beta — 9.213.1-beta.5

Experimental fork of JARVIS 9.213.0; not an upstream release. The user's standalone Windows benchmark demonstrated successful live OAuth, refresh-token rotation, post-refresh inference, all eight models, multi-turn history, simulated read-only tools and synthetic PNG vision. The benchmark is narrow and does not establish safe autonomous device control or live camera reliability.

## Beta 5 changes

- Integrated setup pairing wizard and admin dashboard account management.
- Windows, macOS and Linux helper uses certificate-verified HTTPS instead of SSH. OpenAI requires a local browser callback; phone-only OAuth is not supported.
- Candidate account, host, model catalogue and one fixed inference prompt are validated before coordinated session replacement. Existing local budget is preserved; reauthorizing the same registration may independently invalidate prior credentials at OpenAI.
- No HA Core stop for pairing after the upgrade. See [authentication instructions](chatgpt-subscription.md). Real HA route registration, HTTPS proxy and live account lifecycle remain to be validated.

## Beta 4 changes

- Carry interactive request context through the camera vision and camera reasoning executor. Manual camera requests originating in chat can use the subscription with background requests disabled. Automatic requests remain subject to the background guard. Live camera validation remains necessary.

## Beta 3 changes

- Preserve interactive request context across Home Assistant executor threads, preventing user conversations from being treated as blocked background requests. Background protection remains enabled. A live Home Assistant chat retest is required.

## Beta 2 changes

- Explicit provider labels in setup and options menus prevent a blank subscription choice when translations are stale or incomplete. UK English strings are also included.
- Selecting ChatGPT Subscription immediately validates the imported session; a successful model catalogue lookup returns to the menu without an empty form. Failure shows sign-in recovery instructions.
- Initial conversation model defaults to gpt-6-luna (fastest observed in the two-turn conversation benchmark); existing valid selections are preserved. The optional optimised preset remains unchanged because it favours combined reasoning and tool latency for Main Agent. No relative model price or allowance multiplier was established.

Existing beta 1 installations can redownload beta 2 and restart HA without reauthorizing a working session. Refresh the browser if old translations remain cached.

## Before installation

- Obtain and download a **full Home Assistant backup** (with encryption/recovery key stored securely) before changing any integration.
- Record the installed upstream Jarvis version, repository URL, provider choices, and current Observer/automation settings. Back up `/config/custom_components/jarvis`, `/config/jarvis`, and the HA configuration including `.storage` and `secrets.yaml`. Do not share these files or include them in Git. The full backup is the authoritative rollback.
- Disable automatic Jarvis updates and disable Observer, camera-triggered AI analysis, autonomous device actions, and Jarvis-triggering automations during trial. Keep independent HA safety systems enabled. Do not disable smoke/fire/water alarms or independent protective automations.
- This fork uses the same HA domain `jarvis` as upstream. Never install two copies together or uninstall the HA integration entry as part of this code-only trial. If HACS refuses a duplicate repository/domain, use the manual code-only replacement below instead of removing the existing HA entry.

## HACS installation

1. Open HACS > menu > Custom repositories. Add `https://github.com/VulcanB2XH558/jarvis-aio` as type Integration.
2. Open the fork repository, choose Download/Redownload, enable beta versions if needed, and explicitly choose `v9.213.1-beta.5`. Do not select the default branch (it is unchanged upstream code). If unavailable, use the manual route; do not choose an unrelated upstream version.
3. Restart Home Assistant. Verify startup logs, the existing integration entry, and Settings > AI Models. If HACS cannot manage two repositories for the same domain, do not try to force it: use the manual procedure.

## Manual code-only installation

Use the **source archive of the beta tag**, or the branch archive only when no release is available and you have confirmed the exact tested commit. Extract locally. Stop HA Core (keep SSH/file access available), move the existing `/config/custom_components/jarvis` directory to a private backup outside `custom_components`, and copy the entire release's `custom_components/jarvis` directory to that location. Never overlay old files; never replace the whole /config directory. Preserve ownership and permissions. Restart HA Core. Keep HACS auto-updates disabled while trialling a manual replacement.

## Sign-in

On Windows from the checked-out beta source:
```powershell
py -3.12 -m venv .venv-siwc
.\.venv-siwc\Scripts\python.exe -m pip install httpx "PyJWT[crypto]"
.\.venv-siwc\Scripts\python.exe scripts\chatgpt_windows_setup.py root@homeassistant.local --port 22
```
Use the SSH user, host and port that actually expose the HA runtime's /config directory. Stop HA Core for this transfer; verify SSH host key. The helper opens official OpenAI authentication and transfers credentials over encrypted SSH. Restart HA Core and run JARVIS > Settings > AI Models > Test Connection. This sends one fixed prompt only. Check the plan usage settings and turn off extra credit spending if desired.

## Preset and protection

Apply **Optimised ChatGPT Subscription** in Settings > AI Models after the connection test passes. It selects gpt-6.1-terra for Main Agent, Reasoning, camera reasoning and Review (review disabled), gpt-6-luna for Fast Chat, Classifier and Vision. It does not enable the observer or camera features, fast routing, or autonomous actions. Subscription background requests remain blocked by default; explicitly enable only when ready.

The local rolling 24-hour ceilings default to 100 total requests, of which at most 20 may be background. These are configurable local counts, not OpenAI's plan balance or billing limits. Failed attempts consume a reservation. A user-turn context is treated as interactive; calls without that context are conservative background calls. The local ledger persists across restarts. Rate/allowance failures pause requests for one hour, auth/rejected-request failures for 15 minutes, recognized connection failures for two minutes. The explicit admin Test Connection can probe during cooldown within the total ceiling, and clears a pause only on success. A rejected access token is marked expired for the next request; inference is never automatically replayed for that reason. Reauthorize with the Windows helper if refresh fails.

Vision input is enabled only for the eight model IDs proven in the standalone synthetic test. Camera pipelines and real device calls require live HA validation. Start with text, then harmless read-only requests, then one manual image; do not enable autonomous action until independently reviewed. Other configured non-subscription providers and unrelated automations are outside this guard and may have their own charges.

## Rollback

1. Disable Jarvis background activity and automations that call Jarvis. Keep independent HA safety automations active.
2. Disconnect the beta agent in ChatGPT account settings. Keep credentials private; do not copy the beta OAuth files into other integrations.
3. Stop HA Core, restore the previous `custom_components/jarvis` directory from the code backup (remove the beta directory first), and restore the backed-up Jarvis configuration/provider selections. If a migration or config change affected other data, restore the full verified HA backup instead.
4. Restart HA and confirm the previous provider, conversation agent, logs, entities and automations work. Re-enable the original HACS repository and updates only after confirming the previous version is active. The subscription-specific session directory may remain under .storage; remove it only after disconnecting and after confirming rollback, without touching other HA storage.
5. If startup fails, use HA backup restore/recovery from the host or supervisor rather than editing arbitrary .storage files.

See [HACS integration installs](https://www.hacs.dev/docs/use/repositories/type/integration/) and [HACS backups](https://www.hacs.dev/docs/use/data/). This beta is not an upstream HACS listing or a guarantee of production readiness. Offline checks and standalone tests are not a substitute for full upstream regression and live Home Assistant runtime tests.
