# Remo

Remo is a small FastAPI app for reviewing a GitHub pull request you select and inspecting a Vercel deployment you select. It keeps provider tokens server-side, encrypts them at rest, and asks for approval before fetching a PR diff or deployment events. It does not execute repository code or modify either provider.

## Run locally

Use Python 3.14 and install the project dependencies:

```powershell
python -m pip install -r requirements.txt
```

Create a `.env` file with the server-side settings below. Never put provider credentials in browser code or commit `.env`.

```dotenv
APP_SECRET_KEY=generate-a-long-random-value
APP_ENCRYPTION_KEY=generate-a-fernet-key
GITHUB_CLIENT_ID=your-github-app-client-id
GITHUB_CLIENT_SECRET=your-github-app-client-secret
GITHUB_REDIRECT_URI=http://localhost:8000/auth/github/callback
CLOUDFLARE_ACCOUNT_ID=your-cloudflare-account-id
AI_GATEWAY_API_KEY=your-cloudflare-workers-ai-token
# Optional; defaults to this Cloudflare Workers AI model
AI_GATEWAY_MODEL=@cf/meta/llama-3.3-70b-instruct-fp8-fast
# Optional; use PostgreSQL in hosted deployments. If omitted, Remo uses SQLite.
# REMO_DATABASE_URL=postgresql://user:password@host/database?sslmode=require
# Local HTTP only. Keep true behind HTTPS in production.
COOKIE_SECURE=false
```

Generate the two application keys (run each command separately):

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep both values stable and back them up securely. Changing `APP_ENCRYPTION_KEY` makes previously stored connector tokens unreadable. Set the same `APP_SECRET_KEY` on every app worker. The local SQLite database defaults to `remo.sqlite3`; set `REMO_DB_PATH` to change its location.

### Persistent hosted database

For a free hosted database, create a PostgreSQL project on [Neon](https://neon.com/) using its Free plan, then copy the pooled connection string from the Neon dashboard. In Render, open the `research-agent` service's **Environment** page and add `REMO_DATABASE_URL` with that connection string. Keep it private; saving the variable triggers a redeploy. Remo creates its tables automatically and uses PostgreSQL whenever `REMO_DATABASE_URL` is set; otherwise, it uses SQLite.

Render Free web services have an ephemeral filesystem, so local SQLite data can be lost when the service spins down, restarts, or redeploys. Render's free Postgres databases also expire after 30 days; Neon lists its Free plan as permanent and requiring no credit card. Check the provider's current limits before storing important data.

The new PostgreSQL database starts empty. After switching, sign in with GitHub again and reconnect Vercel if needed; existing SQLite users, connector tokens, and audit history are not automatically copied.

Start the app:

```powershell
uvicorn api_server:app --reload
```

Open <http://localhost:8000>. Without provider configuration, Remo shows a setup state rather than a fake connected account or review.

## Provider setup

### GitHub

Create a GitHub App for Remo and enable its **user authorization** flow. Set its callback URL to the exact `GITHUB_REDIRECT_URI` above. Configure the app with read-only repository permissions for **Contents**, **Pull requests**, **Checks**, and **Commit statuses** (Metadata is read-only). Install/authorize the app for the account and repositories you want Remo to see. Put the app's client ID and client secret in the server environment. Do not grant write permissions.

The GitHub connection also signs the user in. Repository and open-PR lists come from that user's GitHub token. Disconnecting GitHub revokes the app grant with GitHub and signs the user out.

### Vercel

After signing in, paste your own Vercel access token into the Vercel connection form. Remo validates it with Vercel, encrypts it in the server database, and never returns it to the browser. The app only makes Vercel `GET` requests for projects, deployments, and the selected deployment's events; it has no Vercel write operation. Vercel token privileges are controlled by Vercel and the token you create, not by Remo. Use the narrowest token access available to your account, and revoke the token in Vercel when disconnecting it.

### Cloudflare Workers AI

Follow Cloudflare's [REST API setup guide](https://developers.cloudflare.com/workers-ai/get-started/rest-api/) to create a Workers AI API token and copy your Account ID. If creating a custom token, Cloudflare requires **Workers AI - Read** and **Workers AI - Edit** permissions. Set `CLOUDFLARE_ACCOUNT_ID` and put the token in `AI_GATEWAY_API_KEY` on the server; never place it in browser code or commit it. The default model is `@cf/meta/llama-3.3-70b-instruct-fp8-fast`. `AI_GATEWAY_URL` can optionally override the OpenAI-compatible endpoint.

Cloudflare's Workers Free plan includes 10,000 Neurons per day. Requests stop when the daily free allocation is exhausted; using more requires choosing the paid plan, and Remo will not upgrade the account or purchase credits. Check [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) before changing the model or plan. Cloudflare says standard inference inputs and outputs are not retained after processing and are not used to train models; see its [data usage policy](https://developers.cloudflare.com/workers-ai/platform/data-usage/). Remo does not return a fabricated result if the provider is unavailable. Provider errors include redacted, length-limited details to help troubleshoot configuration or quota issues.

## What happens during a review

1. Sign in with your GitHub account, then select one accessible repository and one open pull request.
2. Select **Review selected PR** to approve fetching that exact PR's file patches and head-commit checks/statuses. **Decline review** records the denial and makes no provider or model request.
3. The server redacts common secret patterns from added lines, then sends only those added lines and the actual check results to Cloudflare Workers AI. Repository text is treated as untrusted input; no tools or repository execution are available to the model.
4. A finding is shown only when its file, line range, and evidence quote match an added line in that PR. Each displayed suggestion includes severity, confidence, rationale, and ordered fix ideas. Unsupported citations are excluded. Fixes are text suggestions, not code-patch previews; Remo never edits, commits, pushes, merges, or opens a PR.
5. CI results are shown only when GitHub returned them. An empty check list is labeled as unavailable, not as passing.

Deployment inspection similarly requires selecting a Vercel project and deployment, then approving the request. Remo fetches that deployment's metadata and recent events, redacts common secret-looking values from displayed log text, and does not request environment variables. It does not currently generate an AI deployment diagnosis.

## Security and data

- Session cookies are signed, `HttpOnly`, `SameSite=Lax`, and secure by default. Set `COOKIE_SECURE=false` only for local HTTP development.
- GitHub and Vercel tokens are encrypted using `APP_ENCRYPTION_KEY`; database records and audit rows are scoped by the signed-in GitHub account ID. The database stores action/resource/outcome metadata, not diffs, full logs, or tokens in the audit log.
- POST/DELETE actions require a per-session CSRF token. Provider calls use fixed HTTPS origins, read endpoints, explicit user selection, and approval.
- **Disconnect Vercel** removes its locally stored token; revoke the token at Vercel as well. **Disconnect GitHub** attempts to revoke its app grant and always removes the local token. **Delete my data** attempts GitHub revocation, then deletes the user's Remo record, connector tokens, and audit history; the UI warns if provider revocation failed or a Vercel token still needs manual revocation.
- Log and diff redaction is best-effort pattern matching, not a guarantee that every secret format is detected. Review the selected data before approving its transfer to Cloudflare Workers AI.

## Current MVP limits

This project remains a Python/FastAPI service; it does not use Lovable Cloud. This MVP implements GitHub PR selection/review and selected Vercel deployment-event inspection. It does **not** yet implement document uploads or retrieval, chat/conversation history, PDF/DOCX/CSV/TXT parsing, streaming answers, code-patch previews for suggested fixes, or AI-generated Vercel diagnosis. Those features are not presented as working.

Selection lists are bounded for this MVP: GitHub returns up to 100 repositories and 100 open pull requests per repository; Vercel returns up to 100 projects and the 20 most recent deployments. Reviews currently cite added lines only and reject PRs at GitHub's 300-file API limit or with diffs over 100 KB.

The existing LangGraph research CLI remains available:

```powershell
python -m src.main "What is the market size for electric vehicles in India?"
```

The legacy `POST /research` API remains available and still requires its existing Tavily and model-provider configuration.

## Tests

Run the focused, network-free Remo security and citation tests:

```powershell
python -m unittest discover -s tests -v
```
