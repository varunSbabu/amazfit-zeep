# Using zepp-mcp from your phone

The phone apps cannot start a local program, so this mode runs the server on a
host. Each person connects their own Zepp account and sees only their own data.
The normal local setup is unchanged.

## 1. Deploy on Render

1. Push this repository to your own GitHub account.
2. In the [Render dashboard](https://dashboard.render.com), choose
   **New > Blueprint** and select the repository. There is nothing to fill in:
   Render generates the one secret, `ZEPP_SECRET_KEY`.
3. Open `https://YOUR-SERVICE.onrender.com/healthz`. It should show
   `{"status":"ok"}`.

The free plan sleeps after 15 minutes without use and takes about a minute to
wake, so the first question after a break may time out. Ask again, or use a
paid plan.

Any host that runs a Dockerfile over HTTPS works. Outside Render, also set
`ZEPP_PUBLIC_URL` to the server's address with no path, and `ZEPP_SECRET_KEY`
to 32 or more random characters. It listens on `PORT`, 8000 by default. Run one
instance only: sign-in codes and sign-in limits are held in memory.

### Limiting who can use it

Anyone who has the address can connect their own Zepp account. To restrict it
to people you choose, set `ZEPP_INVITE_CODE`; the sign-in page then asks for it.

## 2. Connect an assistant

Each person does this once, with `https://YOUR-SERVICE.onrender.com/mcp`.

- **Claude:** on [claude.ai](https://claude.ai/customize/connectors) in a
  browser, add a custom connector with that URL. If asked how to register,
  choose automatic registration (DCR). Sign in with your Zepp email and
  password. The connector then belongs to your account, including the phone app.
- **ChatGPT:** on the web, choose **Plugins > + > Add custom MCP server**,
  enter the URL and choose OAuth. OpenAI describes custom servers as web only
  and lists Business, Enterprise and Edu plans.

Zepp sign-ins last about 30 days, after which the assistant asks you to connect
again. Accounts that only use Google, Apple or similar may need a Zepp password
first.

## What the server handles

Zepp has no public sign-in for outside apps, so people type their Zepp password
into this server's page. If you run it for others, they are trusting you with
that, and with health data passing through. Tell them so.

- **Passwords** are sent to Zepp once and not stored or logged.
- **Zepp sign-ins** are encrypted into the tokens each person's assistant holds.
  The server keeps no user list. Someone with both a person's token and
  `ZEPP_SECRET_KEY` could read that person's Zepp data, so guard the key.
- **Health data** is cached in memory for up to an hour and never written to disk.
- **To disconnect everyone**, change `ZEPP_SECRET_KEY`. One connection cannot be
  ended from the server; its owner removes the connector in their assistant.

## Limits

- Three failed sign-ins for one account pause it for an hour, to stay clear of
  Zepp's 10-attempt lockout. Thirty across everyone in 15 minutes pause all new
  sign-ins. Existing connections keep working.
- Only Claude and ChatGPT callback URLs are accepted.
- `zepp_raw_request` is not available, because it can return details the other
  tools remove, such as device pairing keys.

## Keeping it running

Updates, re-connecting, secrets and troubleshooting are in
[maintenance.md](maintenance.md).
