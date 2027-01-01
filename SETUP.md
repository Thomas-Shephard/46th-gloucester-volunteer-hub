# Volunteer Hub setup

## Run locally

Install Python 3.13, uv and Node.js 24.

1. Copy [.env.example](.env.example) to `.dev.vars`.
2. Use a separate Google Cloud project for development. Register `http://localhost:8787/api/auth/callback` on its OAuth client.
3. Fill in `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and a random `SESSION_SECRET` (32+ characters). Keep the default `APP_ORIGIN`.

```sh
uv sync --locked
npm ci
npx wrangler d1 migrations apply UPLOADS --local
npm run dev
```

Both `npm run dev` and `npm run build` generate `pylock.toml` from `uv.lock` and sync the Worker packages.
If Pywrangler needs a different wheel, verify its version and SHA-256 against the Pyodide release before updating [the Worker pins](tools/sync_worker.py).

## Tests

Browser tests use the production assets in `dist`. Rebuild after editing files in `public`.

```sh
npm run build
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked ty check
uv run --locked playwright install --only-shell chromium
uv run --locked python -m unittest discover -b -s tests
node --test tests/*.test.cjs
npx --no-install wrangler deploy --dry-run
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

Running the Volunteer Hub locally still uploads photos to Google Drive. Use a separate development service account with Contributor access only to a test folder in a shared drive. Set `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` in `.dev.vars` to that folder's ID.

The Volunteer Hub uses `drive.file` for uploads and `drive.metadata.readonly` to find existing albums and check photo checksums.

For an existing archive, generate the index before the first upload.

```sh
uv run --locked --env-file .dev.vars python -m tools.index_photos
```

Check the photo and original checksum counts, then import the SQL files in numerical order.

```sh
npx wrangler d1 execute UPLOADS --local --file .local/photo-index/001.sql
```

## Production

Set `APP_ORIGIN` to `https://volunteers.<domain>` and register `https://volunteers.<domain>/api/auth/callback` as a Google OAuth redirect URI.

Once HTTPS works, add a Cloudflare response header rule for HTTPS requests to `volunteers.<domain>`. Set `Strict-Transport-Security` to `max-age=31536000`.

Pause uploads until the import finishes. Rename `.local/photo-index` if it already exists. Put the production archive ID and service account credentials in `.dev.vars.production`.

Use `--local` for development. The `--remote` commands below write to production even if Wrangler displays `preview`.

```sh
uv run --locked --env-file .dev.vars.production python -m tools.index_photos
npx wrangler d1 migrations apply UPLOADS --remote
```

Check the counts before importing the first file.

```sh
npx wrangler d1 execute UPLOADS --remote --file .local/photo-index/001.sql
```

If the scanner produced more files, repeat the last command with `002.sql`, `003.sql` and so on. On Cloudflare Free, check the remaining D1 writes and import one file per UTC day.
