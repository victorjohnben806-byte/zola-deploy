# Zola production baseline

This folder is a production-safe baseline of the Zola application source.

## Before deployment

1. Put the new Groq and Fireflies keys in the hosting provider's secret manager/environment variables.
2. Generate a strong random `FLASK_SECRET_KEY` and store it as a secret.
3. Keep Google OAuth client credentials, Firebase service-account credentials, user token files, SQLite databases, and `database.json` out of source control.
4. Configure HTTPS and the production Google OAuth redirect URI.
5. Use a production WSGI server rather than Flask's development server.
6. Do not enable `OAUTHLIB_INSECURE_TRANSPORT` in production.

## Important

The original development project contained credentials and user data. Keep the original local copy private and do not commit it to a public repository.
