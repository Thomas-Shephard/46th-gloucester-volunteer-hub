# Volunteer Hub setup

## Run locally

Install Python 3.13, uv and Node.js 24.

1. Copy [.env.example](.env.example) to `.dev.vars`.
2. Register `http://localhost:8787/api/auth/callback` in Google OAuth.
3. Fill in `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and a random `SESSION_SECRET` (32+ characters). Keep the default `APP_ORIGIN`.

```sh
uv sync --locked
npm ci
npm run build
npx wrangler d1 migrations apply UPLOADS --local
uv run pywrangler dev
```

## Tests

```sh
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked ty check
uv run --locked playwright install --only-shell chromium
uv run --locked python -m unittest discover -b -s tests
node --test tests/*.test.cjs
uv run --locked pywrangler sync
node --test tests/*.integration.cjs
```

## Access

Set `name`, `domain` and `volunteers_group` in [group.py](src/hub/group.py).

- All verified Workspace accounts in `domain` can sign in.
- External volunteers must be active direct members of `volunteers_group`. Enable the Admin SDK and grant the service account Groups Reader.

| Setting | Service account JSON |
| --- | --- |
| `GOOGLE_SERVICE_ACCOUNT_EMAIL` | `client_email` |
| `GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY` | `private_key` |

Sessions renew for 90 days. Google access is rechecked daily, so removal can take 24 hours. Changing the domain or group ends existing sessions.

## Links

Edit [group.py](src/hub/group.py) to add or reorder links.

See [.env.example](.env.example) for the optional links.

## Scoutworks events

Set `SCOUTWORKS_API_KEY` to a Scoutworks key with only the `events:read` scope.

## Photo uploads

Set `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` to the shared drive or folder ID and grant the service account write access.

Initialise the Drive index in the `UPLOADS` D1 database before uploading.

Use a separate test folder for local development.

### Optional photo descriptions

Set `CLOUDFLARE_ACCOUNT_ID` and a Workers AI token in `CLOUDFLARE_AI_TOKEN` to enable descriptions for new uploads. Each minute the Worker sends one verified photo's Drive thumbnail to Workers AI and adds a short description to the filename. Uploads don't wait for this.

## Production

Set `APP_ORIGIN` to `https://volunteers.<domain>` and register `https://volunteers.<domain>/api/auth/callback` as a Google OAuth redirect URI.
