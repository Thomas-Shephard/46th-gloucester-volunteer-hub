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

Running the Hub on your PC still uploads photos to Google Drive. For development, create a separate Google Drive folder and give the service account write access. Set `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` in `.dev.vars` to that folder's ID.

For an existing archive, check the service account can read its photos with `drive.file`. Generate the index before the first upload.

```sh
uv run --locked --env-file .dev.vars python -m tools.index_photos
```

Check the photo and original checksum counts, then import the SQL files in numerical order.

```sh
npx wrangler d1 execute UPLOADS --local --file .local/photo-index/001.sql
```

## Production

Set `APP_ORIGIN` to `https://volunteers.<domain>` and register `https://volunteers.<domain>/api/auth/callback` as a Google OAuth redirect URI.

Once HTTPS works, add a Cloudflare response header rule for HTTPS requests to `volunteers.<domain>` only. Set `Strict-Transport-Security` to `max-age=31536000`.

Pause uploads until the import finishes. Rename `.local/photo-index` if it already exists. Put the production archive ID and service account credentials in `.dev.vars.production`.

Copy `wrangler.jsonc` to `wrangler.local.jsonc` and set the production database ID.

```sh
uv run --locked --env-file .dev.vars.production python -m tools.index_photos
npx wrangler d1 migrations apply UPLOADS --remote --config wrangler.local.jsonc
```

Check the counts before importing the first file.

```sh
npx wrangler d1 execute UPLOADS --remote --config wrangler.local.jsonc --file .local/photo-index/001.sql
```

If the scanner produced more files, repeat the last command with `002.sql`, `003.sql` and so on. On Cloudflare Free, check the remaining D1 writes and import one file per UTC day.
