# Using zepp-mcp from your phone

The phone apps cannot start a local program, so this mode runs the server on a
host and puts a login in front of it. The normal local setup is unchanged.

**What changes for your privacy.** Your Zepp password is stored as a secret
with the host, and your health data passes through it. If you would rather
avoid that, use the local setup.

## 1. Deploy on Render

1. Push this repository to your own GitHub account.
2. In the [Render dashboard](https://dashboard.render.com), choose
   **New > Blueprint** and select the repository. It reads `render.yaml`.
3. Enter `ZEPP_EMAIL`, `ZEPP_PASSWORD` and `ZEPP_TIMEZONE` (such as
   `Asia/Kolkata`) when asked. Render generates the other two secrets.
4. After it deploys, open the service's **Environment** page and copy
   `ZEPP_ACCESS_PASSWORD` into your password manager. You need it in step 2.
5. Open `https://YOUR-SERVICE.onrender.com/healthz`. It should show
   `{"status":"ok"}`.

The free plan sleeps after 15 minutes without use and takes about a minute to
wake, so the first question after a break may time out. Ask again, or use a
paid plan.

Any host that runs a Dockerfile over HTTPS works. Outside Render, also set
`ZEPP_PUBLIC_URL` to the server's address with no path, and choose your own
`ZEPP_ACCESS_PASSWORD` (16 or more characters) and `ZEPP_SECRET_KEY` (32 or
more random characters). It listens on `PORT`, 8000 by default. Run one
instance only: login codes are held in memory.

## 2. Connect your assistant

Use `https://YOUR-SERVICE.onrender.com/mcp`.

- **Claude:** on [claude.ai](https://claude.ai/customize/connectors) in a
  browser, add a custom connector with that URL. If asked how to register,
  choose automatic registration (DCR). Enter the access password on the login
  page. The connector then belongs to your account, including the phone app.
- **ChatGPT:** on the web, choose **Plugins > + > Add custom MCP server**,
  enter the URL and choose OAuth. OpenAI describes custom servers as web only
  and lists Business, Enterprise and Edu plans.

## Security

- Every request needs a token from the login page. Only Claude and ChatGPT
  callback URLs are accepted.
- Ten wrong passwords in 15 minutes pause new logins. Existing connections
  keep working.
- Access tokens last an hour and renew for up to 90 days from last use.
- **To sign out everything**, change `ZEPP_SECRET_KEY`. One connection cannot
  be revoked by itself.
- `zepp_raw_request` is not available remotely, because it can return details
  the other tools remove, such as device pairing keys.
