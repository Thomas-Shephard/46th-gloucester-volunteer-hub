# Volunteer Hub setup

## Run locally

Install Python 3.13, uv and Node.js 24. Copy [.env.example](.env.example) to `.dev.vars` and keep it out of Git. Local credentials can access real services.

Register `http://localhost:8787/api/auth/callback` in Google OAuth. Set `APP_ORIGIN` to `http://localhost:8787`, fill in the Google client ID and secret, and generate a random session secret of at least 32 characters.

```powershell
uv sync --locked
uv run pywrangler dev
```

## Group settings

Edit [src/group.py](src/group.py) for your group.

- Set `NAME` and `SHORT_NAME` for sign-in, page titles and the first links heading.
- Set `DOMAIN` to your trusted Google Workspace domain and `VOLUNTEERS` to your volunteer Google Group. Every verified account in the trusted domain qualifies. Changing either setting requires everyone to sign in again.
- Set `PRODUCTION` to the HTTPS origin without a trailing slash. Register that origin followed by `/api/auth/callback` in Google OAuth.

## Volunteer access

Set `DRIVE_CREDENTIALS` to the service account JSON on one line in single quotes and `DRIVE_SERVICE_ACCOUNT` to its email. External volunteers need active direct membership of the configured Google Group. Enable the Admin SDK and give the service account the Groups Reader role.

Google checks the account again after 24 hours. The session has a 90-day idle timeout. Remove departing external volunteers from the group or suspend internal accounts. Access can persist until the next check. Signing out clears the current browser's cookies.

## Links

Edit `LINKS` in display order. Keep private IDs in Worker secrets. Set `ARCHIVE_DRIVE_ID` to the shared drive ID and `GROUP_INCIDENT_ID` and `ACTIVITY_FORM_ID` to the final parts of the forms.gle links. Restrict access at the destinations too.

## Scoutworks

Set `SCOUTWORKS_API_KEY` with only `events:read` to list published events.

## Assets

The files in [public/assets](public/assets/) were downloaded unchanged on 11 December 2026.

- [Nunito Sans](https://github.com/google/fonts/tree/main/ofl/nunitosans) is self-hosted under the [SIL Open Font License](public/assets/nunito-sans-LICENSE.txt). The Hub uses Regular (400) for body text and Black (900) for headings, following the [Scouts brand guidelines](https://prod-cms.scouts.org.uk/media/qhalwrrd/scouts-brand-guidelines-june-2023.pdf).
- The [purple Scouts mark](https://46thgloucesterscoutgroup.org.uk/wp-content/uploads/2021/05/fleur-de-lis-marque-purple-png-1110x1012.png) comes from the 46th Gloucester website.
- The [Google sign-in button](https://developers.google.com/static/identity/images/signin-assets.zip) uses the 4× light pill PNG at 180 × 40 pixels with its original typography and proportions. See [Google’s branding guidelines](https://developers.google.com/identity/branding-guidelines).
