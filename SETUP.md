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
uv run pywrangler dev --local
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

Use a separate test folder locally. Initialise each folder or shared drive once, before the first upload. Keep it unchanged during the scan and import.

1. Set `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` and the uploader's two service account variables in your shell. The scanner ignores `.dev.vars`.
2. Run `uv run --locked python -m tools.index_photos`. It reads image metadata only. Check the photo count against Drive before importing.
3. After applying the migration, import the files in numerical order, starting with `npx wrangler d1 execute UPLOADS --local --file .local/photo-index/001.sql`. The last file checks the photo count before enabling uploads.

On Cloudflare Free, check the account's remaining D1 writes and import one file per UTC day. Each file contains up to 15,000 photos. Index updates also count towards the daily limit.

For production, check the uploader can read existing photos with `drive.file`. Copy `wrangler.jsonc` to `wrangler.local.jsonc`, set the production database ID and replace `--local` with `--remote --config wrangler.local.jsonc` for migration and import.

## Production

Set `APP_ORIGIN` to `https://volunteers.<domain>` and register `https://volunteers.<domain>/api/auth/callback` as a Google OAuth redirect URI.
