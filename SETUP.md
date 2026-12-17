# Volunteer Hub setup

## Run locally

Install Python 3.13, uv and Node.js 24. Copy [.env.example](.env.example) to `.dev.vars` and keep it out of Git. Local credentials can access real services.

Register `http://localhost:8787/api/auth/callback` in Google OAuth. Set `APP_ORIGIN` to `http://localhost:8787`, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, and generate a random `SESSION_SECRET` of at least 32 characters.

```powershell
uv sync --locked
npm install --no-save --package-lock=false wrangler@4.173.1
uv run pywrangler dev
```

Run the Python unit tests with `uv run --locked python -m unittest discover -s tests`. For the local Worker integration test, run `uv run --locked pywrangler sync` followed by `node --test tests/*.integration.cjs`. It uses a loopback server and synthetic data.

## Group settings

Edit [src/hub/group.py](src/hub/group.py) for your group.

- Set `name` for sign-in, page titles and the first links heading.
- Set `domain` to your trusted Google Workspace domain and `volunteers_group` to the email address of your volunteer Google Group. Every verified account in the trusted domain qualifies. Changing either setting requires everyone to sign in again.
- Register `https://volunteers.<domain>/api/auth/callback` in Google OAuth. For a different hostname, update the `production_origin` property in `group.py` too.

## Volunteer access

Use the service account's `client_email` for `GOOGLE_SERVICE_ACCOUNT_EMAIL` and its `private_key` for `GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY`. In `.dev.vars`, copy the private key value with its double quotes and `\n` escapes. For a Cloudflare secret or process environment variable, use the PEM text with real line breaks and no surrounding quotes.

External volunteers need active direct membership of the configured Google Group. Enable the Admin SDK and give the service account the Groups Reader role.

Google checks the account again after 24 hours. Successful requests extend the session by 90 days at most once an hour. Remove departing external volunteers from the group or suspend internal accounts. Access can persist until the next check. Signing out clears the current browser's cookies.

## Links

Edit `links` in display order. Keep private IDs in Worker secrets. Set `GOOGLE_DRIVE_ARCHIVE_ID` to the shared drive ID and `GROUP_INCIDENT_FORM_ID` and `ACTIVITY_NOTIFICATION_FORM_ID` to the final parts of the forms.gle links. Restrict access at the destinations too.

## Scoutworks

Set `SCOUTWORKS_API_KEY` with only `events:read` to list published events.

## Assets

The files in [public/assets](public/assets/) were downloaded unchanged on 11 December 2026.

- [Nunito Sans](https://github.com/google/fonts/tree/main/ofl/nunitosans) is self-hosted under the [SIL Open Font License](public/assets/nunito-sans-LICENSE.txt). The Hub uses Regular (400) for body text and Black (900) for headings, following the [Scouts brand guidelines](https://prod-cms.scouts.org.uk/media/qhalwrrd/scouts-brand-guidelines-june-2023.pdf).
- The [purple Scouts mark](https://46thgloucesterscoutgroup.org.uk/wp-content/uploads/2021/05/fleur-de-lis-marque-purple-png-1110x1012.png) comes from the 46th Gloucester website.
- The [Google sign-in button](https://developers.google.com/static/identity/images/signin-assets.zip) uses the 4× light pill PNG at 180 × 40 pixels with its original typography and proportions. See [Google’s branding guidelines](https://developers.google.com/identity/branding-guidelines).
