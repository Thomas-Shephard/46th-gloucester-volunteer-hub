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
