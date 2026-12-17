# Volunteer Hub setup

## Run locally

Install Python 3.13, uv and Node.js 24. Copy [.env.example](.env.example) to `.dev.vars` and keep it out of Git. Local credentials can access real services.

Register `http://localhost:8787/api/auth/callback` in Google OAuth. Set `APP_ORIGIN` to `http://localhost:8787`, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, and generate a random `SESSION_SECRET` of at least 32 characters.

```powershell
uv sync --locked
npm install --no-save --package-lock=false wrangler@4.173.1
npx wrangler d1 migrations apply UPLOADS --local
uv run pywrangler dev
```

Run the Python unit tests with `uv run --locked python -m unittest discover -s tests`. For the local Worker integration test, run `uv run --locked pywrangler sync` followed by `node --test tests/*.integration.cjs`. It uses a loopback server and synthetic data.

## Group settings

Edit [src/hub/group.py](src/hub/group.py) for your group.

- Set `name` for sign-in, page titles and the first links heading.
- Set `domain` to your trusted Google Workspace domain and `volunteers_group` to the email address of your volunteer Google Group. Every verified account in the trusted domain qualifies. Changing either setting requires everyone to sign in again.
- The `production_origin` defaults to `https://volunteers.<domain>`. If you use another hostname, set its HTTPS origin without a trailing slash. Update the HTTPS hostname in `public/_headers` to match. Register that origin followed by `/api/auth/callback` in Google OAuth.

## Volunteer access

Use the service account's `client_email` for `GOOGLE_SERVICE_ACCOUNT_EMAIL` and its `private_key` for `GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY`. In `.dev.vars`, copy the private key value with its double quotes and `\n` escapes. For a Cloudflare secret or process environment variable, use the PEM text with real line breaks and no surrounding quotes.

External volunteers need active direct membership of the configured Google Group. Enable the Admin SDK and give the service account the Groups Reader role.

Google checks the account again after 24 hours. Successful requests extend the session by 90 days at most once an hour. Remove departing external volunteers from the group or suspend internal accounts. Access can persist until the next check. Signing out clears the current browser's cookies.

## Links

Edit `links` in display order. Keep private IDs in Worker secrets. Set `GOOGLE_DRIVE_ARCHIVE_ID` to the shared drive ID and `GROUP_INCIDENT_FORM_ID` and `ACTIVITY_NOTIFICATION_FORM_ID` to the final parts of the forms.gle links. Restrict access at the destinations too.

## Scoutworks

Set `SCOUTWORKS_API_KEY` with only `events:read` to list published events.

## Drive uploads

For local uploads, set `GOOGLE_DRIVE_UPLOAD_ROOT_ID` to a dedicated test folder outside the archive. Localhost rejects the archive ID. In production, set it to the same value as `GOOGLE_DRIVE_ARCHIVE_ID`. Year folders sit directly under the destination. Leave `GOOGLE_DRIVE_UPLOAD_ROOT_ID` unset to keep uploads off.

Never test against the live archive. External membership is checked at batch start, resume and photo moves. File starts and recovery use a 30-minute grant. Already issued Drive transfer URLs remain usable independently.

Apply `0001_uploads.sql` to a fresh D1 database. The baseline cannot upgrade a prototype database that recorded a different migration under that name.

The UPLOADS binding stores folder IDs, per-album counters, checksum reservations and temporary move locks. A checksum maps to one pre-generated Drive ID, even after the five-minute claim expires. The uploader verifies indexed matches against Drive. Files added outside the uploader are not automatically indexed. A missing or changed indexed file needs reconciliation, not automatic replacement.

With uploads stopped, use a fresh database. The index tool starts a temporary local Worker for the read-only scan. Python writes the SQL file after a successful scan. The tool reads `GOOGLE_DRIVE_UPLOAD_ROOT_ID`, `GOOGLE_SERVICE_ACCOUNT_EMAIL` and `GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY` from the process environment. It does not load `.dev.vars`.

1. Apply the migration as above and run `uv run --locked python -m tools.index_drive`. The read-only inventory stops on missing or duplicate checksums.
2. Check the IDs and count against Drive. Confirm the uploader can see the files with the narrower drive.file scope.
3. Run `npx wrangler d1 execute UPLOADS --local --file .local/drive-index.sql`. The final statement enables the scanned root. Never commit this file.

For production, copy `wrangler.jsonc` to ignored `wrangler.local.jsonc` and set the actual Worker name, database name and database ID. Use `--config wrangler.local.jsonc` for deployment and remote D1 commands. Use `--remote` in place of `--local` only after checking the target. Never reset counters or run separate writers for one root. Back up D1 alongside Drive.

## Photo handling

List `album_sections` in display order without Whole Group. Set `founding_year` to the earliest album year. Shared upload links still require sign-in.

The uploader accepts up to 500 photos of 50 MiB each. Two transfers can run at once. To resume in the same browser, sign back in with the original account and reselect the originals within seven days. Recovery stores file details and encrypted references locally. It does not persist photo bytes. Treat Drive upload URLs as secrets.

The browser compresses large JPEGs only when it saves at least 15% and uploads directly to Drive. Moving a duplicate changes its location for everyone.

- Supported EXIF fields include capture dates, offsets, camera and lens models, exposure settings, orientation and copyright. GPS, serial numbers, camera owner, maker notes, EXIF thumbnails and descriptive XMP are omitted. Unsupported layouts can fail preparation. This browser-side filter cannot enforce compliance for other clients or detect identifying information in the picture or retained text.
- The original checksum is a browser-supplied duplicate lookup key. The stored checksum is verified against Drive. A partial transfer requires byte-identical regeneration. If browser updates change the JPEG encoder or an older transfer used different bytes, start a new batch.

## Captions

Set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_AI_TOKEN` to generate descriptions from small previews. Verified uploads with missing descriptions enter `caption_jobs`. The Worker retries one due file per minute. Quota error 3036 pauses processing until midnight UTC.

Wrangler does not run cron automatically. While developing, invoke one tick with `curl.exe http://127.0.0.1:8787/cdn-cgi/local/scheduled`. This can rename a queued file in the configured Drive root. Check deployed CPU usage and successful renames with a non-sensitive test upload before switching to the archive.

## Photo history for administrators

Restrict D1 access and backups to authorised administrators. The app stores the verified Google email in D1. Only opaque references go into private Drive app properties. For a specific Drive file ID, run this query in D1.

```sql
SELECT datetime(a.recorded_at, 'unixepoch') AS verified_utc, a.email,
       a.from_album, a.album, p.digest AS sha256
FROM photo_activity a
JOIN photos p ON p.root = a.root AND p.id = a.file_id
WHERE a.file_id = 'DRIVE_FILE_ID'
ORDER BY a.recorded_at, a.rowid;
```

A blank source album indicates the original upload. Moves add rows. Times reflect verification and may be later than the transfer. Existing imports have no uploader entry. Direct changes in Drive are outside this history. A lost response may need a retry to finish recording the operation.

Pending upload emails are removed from the attempts table on confirmation. Unconfirmed attempts expire after seven days and are cleared when a subsequent batch reserves numbers. Confirmed history has no automatic expiry.

## Before going live

- Configure [Cloudflare rate limiting](https://developers.cloudflare.com/waf/rate-limiting-rules/) on the Hub hostname before traffic reaches the Worker. Check that repeated requests are blocked at the edge and that volunteers sharing Wi-Fi can still sign in and upload large batches.
- Where the plan allows, block requests without the session cookie on protected API routes. Keep `/api/config` and `/api/auth/*` public. Cookie presence alone proves nothing, so always verify the session in the Worker.
- Confirm the service account can see the historical files with the uploader's Drive scope. Build and check the production index while uploads are stopped. Test recovery, permissions, metadata filtering and caption retries on target devices. Configure Worker secrets, the custom domain and `APP_ORIGIN` matching `production_origin` before enabling production uploads.

## Continuous deployment

[GitHub Actions](.github/workflows/build-and-test.yml) runs both test suites and a Worker dry run. Pull requests also need a conventional title. Production deployment is disabled by default.

1. Prepare the Worker, custom domain, D1 schema and archive index. Keep Worker and database names in `wrangler.jsonc` consistent with production. The workflow replaces only the database ID.
2. Restrict the GitHub `production` environment to the `main` branch. Add the environment secret `CLOUDFLARE_API_TOKEN` and environment variables `CLOUDFLARE_ACCOUNT_ID` and `D1_DATABASE_ID`. Store application credentials in Cloudflare.
3. Set the repository variable `DEPLOY_ENABLED` to `true` when ready. The next successful push to main deploys the Worker and static files. Set it to `false` to skip future deployments. Database migrations remain manual.

## Assets

The files in [public/assets](public/assets/) were downloaded unchanged on 11 December 2026.

- [Nunito Sans](https://github.com/google/fonts/tree/main/ofl/nunitosans) is self-hosted under the [SIL Open Font License](public/assets/nunito-sans-LICENSE.txt). The Hub uses Regular (400) for body text and Black (900) for headings, following the [Scouts brand guidelines](https://prod-cms.scouts.org.uk/media/qhalwrrd/scouts-brand-guidelines-june-2023.pdf).
- The [purple Scouts mark](https://46thgloucesterscoutgroup.org.uk/wp-content/uploads/2021/05/fleur-de-lis-marque-purple-png-1110x1012.png) comes from the 46th Gloucester website.
- The [Google sign-in button](https://developers.google.com/static/identity/images/signin-assets.zip) uses the 4× light pill PNG at 180 × 40 pixels with its original typography and proportions. See [Google’s branding guidelines](https://developers.google.com/identity/branding-guidelines).
