# Volunteer Hub setup

## Run locally

Install Python 3.13, uv and Node.js 24.

1. Copy [.env.example](.env.example) to `.dev.vars`.
2. Register `http://localhost:8787/api/auth/callback` in Google OAuth.
3. Fill in `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and a random `SESSION_SECRET` (32+ characters). Keep the default `APP_ORIGIN`.

```sh
uv sync --locked
npm install --no-save --package-lock=false wrangler@4.173.1
npx wrangler d1 migrations apply UPLOADS --local
uv run pywrangler dev
```

## Tests

```sh
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked ty check
uv run --locked playwright install --only-shell chromium
uv run --locked python -m unittest discover -s tests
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

See [.env.example](.env.example) for the optional links. For the photo archive, use the shared drive ID.

## Scoutworks events

Set `SCOUTWORKS_API_KEY` to a Scoutworks key with only the `events:read` scope.

## Drive uploads

Use a fresh `UPLOADS` D1 database. Set `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` to the shared drive or folder ID for both the Photo archive link and uploads. The service account needs write access. Use a test folder locally or leave it blank to hide the link and disable uploads.

Set `founding_year` and order `album_sections` in `group.py`. Omit Whole Group.

### Initialise the index

Stop uploads. Index each root once, even an empty test folder. Apply the migration above first.

1. Export `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` and both service account variables. The scanner ignores `.dev.vars`.
2. Run `uv run --locked python -m tools.index_drive`. The read-only scan stops on missing or duplicate checksums.
3. Check file IDs and counts against Drive. Verify the uploader can read them with `drive.file`.
4. Run `npx wrangler d1 execute UPLOADS --local --file .local/drive-index.sql` to enable the scanned root. Keep the SQL private.

Back up D1 with Drive. Use one writer per root and never reset counters. Reconcile changes made outside the Hub manually.

### Captions

Set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_AI_TOKEN` to caption previews. The Worker retries one file per minute. Quota error 3036 pauses retries until midnight UTC.

To trigger a local retry, run `curl.exe http://127.0.0.1:8787/cdn-cgi/local/scheduled`. This can rename a real Drive file.

<details>
<summary>Upload permissions, recovery and audit history</summary>

The Hub checks external volunteers' membership when they start or resume a batch or move a photo. Upload access lasts 30 minutes. Recovery links expire after seven days. The next batch clears expired URLs. D1 retains the uploader's email and attempt details until verification, then records the upload and clears all attempts for that file. Restrict access to D1 and its backups.

Shared links require sign-in. Upload up to 200 photos (25 MiB each). Moving a duplicate moves it for everyone.

To resume within seven days, use the same browser, account and originals. The browser saves signed receipts and file details. Restart the batch if the browser cannot reproduce identical bytes.

The browser compresses large JPEGs for savings of at least 15%. It removes GPS, owner names and serial numbers but can retain dates, camera details and copyright. Check images and retained text for identifying information. Other clients can bypass filtering.

To look up an upload or move, replace `GOOGLE_DRIVE_PHOTO_ARCHIVE_ID` and `DRIVE_FILE_ID` below.

```sql
SELECT datetime(a.recorded_at, 'unixepoch') AS verified_utc, a.email,
       a.previous_album_id, a.album_id, p.sha256
FROM photo_activity a
JOIN photos p ON p.root_id = a.root_id AND p.file_id = a.file_id
WHERE a.root_id = 'GOOGLE_DRIVE_PHOTO_ARCHIVE_ID' AND a.file_id = 'DRIVE_FILE_ID'
ORDER BY a.recorded_at, a.rowid;
```

A blank source album means an upload. Timestamps record verification. Imports and direct Drive changes have no history here. Retry unconfirmed operations after a lost response.

Confirmed email history has no automatic expiry. Pending emails are removed on confirmation or during a later batch after seven days.

</details>

## Production

Set `APP_ORIGIN` to `https://volunteers.<domain>` and register `https://volunteers.<domain>/api/auth/callback` as a Google OAuth redirect URI.

- Configure the custom domain and Worker secrets. For remote D1 commands, copy `wrangler.jsonc` to `wrangler.local.jsonc`, set the Worker and database names and database ID, then use `--config wrangler.local.jsonc --remote` instead of `--local`. Verify the target before applying migrations and importing the index.
- Test [edge rate limits](https://developers.cloudflare.com/waf/rate-limiting-rules/) with shared Wi-Fi and large batches. If filtering by session cookie, exempt `/api/config` and `/api/auth/*`. Keep Worker authentication enabled.
- Before switching to the archive, test permissions, recovery, metadata filtering, caption retries and Worker CPU usage with non-sensitive files.

### GitHub Actions

1. Match Worker and database names in `wrangler.jsonc` to production. [The workflow](.github/workflows/build-and-test.yml) replaces only the database ID.
2. Restrict the GitHub `production` environment to `main`. Add `CLOUDFLARE_API_TOKEN` as a secret and `CLOUDFLARE_ACCOUNT_ID` and `D1_DATABASE_ID` as variables.
3. Set the repository variable `DEPLOY_ENABLED` to `true` to deploy successful pushes to `main`. Set it to `false` to stop deployments. Migrations remain manual.
