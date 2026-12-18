# Maintaining a hosted zepp-mcp

How to keep a server deployed with [docs/remote.md](remote.md) running,
up to date and secure. `YOUR-SERVICE` below is your Render service's name.

## Routine

| When | What to do |
| --- | --- |
| About every 30 days | Zepp sign-ins expire. Claude or ChatGPT asks you to reconnect: sign in again on the same page. |
| After a long break | On Render's free plan the server sleeps after 15 minutes without use and takes up to a minute to wake. If the first question times out, ask again, or open `https://YOUR-SERVICE.onrender.com/healthz` first. |
| Every month or two | In the Render dashboard, check the service shows **Live** and skim **Logs** for errors that repeat. |

Sleeping loses nothing. Each person's Zepp sign-in is sealed inside the
token their assistant holds, and `ZEPP_SECRET_KEY` survives restarts, so
connections carry on after a wake-up. Only the in-memory response cache and
the failed sign-in counters start afresh.

## Changing the code

The Blueprint sets `autoDeployTrigger: "off"`, so Render deploys only when
asked:

1. Change the code and run the tests:

   ```sh
   uv run pytest
   ```

   Where Windows Application Control blocks the virtual environment's
   `python.exe`, run them with the system Python instead, from the
   repository root:

   ```powershell
   $env:PYTHONPATH = (Get-Location).Path
   py -3.12 -c "import site,sys; site.addsitedir('.venv/Lib/site-packages'); import pytest; sys.exit(pytest.main(['-q','-o','addopts=','tests']))"
   ```

2. Commit and push to GitHub.
3. In Render, choose **Manual Deploy > Deploy latest commit** and wait for
   **Live**.
4. Restart any local client (Claude Desktop: quit it from the system tray,
   not just the window) so a locally launched server loads the new code too.

A failed deploy leaves the previous one running. Its log is under
**Deploys**; an earlier deploy can be redeployed from there.

## Secrets and access

| Setting | Where | Notes |
| --- | --- | --- |
| `ZEPP_SECRET_KEY` | Render | Never share it. Changing it signs everyone out; do that if it may have leaked. |
| `ZEPP_INVITE_CODE` | Render | Changing it stops new sign-ins with the old code. Existing connections keep working. |
| `.env` | Your computer | Holds the Zepp password for local use. It is git-ignored: keep it that way, especially in a public repository. |

- **Changed your Zepp password?** Update `.env` for local use. Hosted
  connections may need reconnecting.
- **Disconnecting one app** is done in that app: remove the connector.
- **Disconnecting everyone** at once means changing `ZEPP_SECRET_KEY`.

## When something breaks

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| A tool times out once | The server was asleep | Ask again |
| Asked to reconnect, or a sign-in error | The Zepp sign-in expired | Reconnect in the app |
| The same error on every question | Zepp changed an endpoint, or a bug | Check Render's **Logs**; compare with the local server |
| Numbers differ from the Zepp app | A decoding gap | Compare the tool's output with the app for the same day; see [known gaps](../README.md#known-gaps) |
| Sign-ins refused for an hour | Three failed attempts for that account | Wait an hour; check the password in the Zepp app first. Zepp itself locks an account after 10 failures. |
| Render shows **Failed** | A broken build | Read the deploy log; redeploy the last good commit meanwhile |

## Occasional upkeep

- **Exercise names.** Strength sets arrive as numeric codes. To name more,
  open a session's **Set Details** in the Zepp app and match it, set by set,
  with the same session from `zepp_list_workouts`. Add the names to
  `BUILT_IN` in `zepp_mcp/exercises.py`, or set `ZEPP_EXERCISE_CODES`
  (locally in `.env`, and on Render under **Environment**).
- **Upstream fixes.** This fork adds hosted mode and coaching tools to
  [DhavalBhimani44/zepp-mcp](https://github.com/DhavalBhimani44/zepp-mcp).
  Fetch it now and then and bring in fixes by hand; the two have diverged.
- **Dependencies.** Render builds from `uv.lock`, so nothing changes until
  the lock does. Update it deliberately (`uv lock --upgrade`), run the
  tests, then deploy.
