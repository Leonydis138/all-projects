# OMNIS Android

Native Android client for the OMNIS governed intelligence platform.

## What this app does

- Connects to an operator-managed OMNIS server over HTTPS.
- Authenticates with a tenant-scoped OMNIS credential (never a shared server administrator token).
- Stores the credential encrypted with Android Keystore and disables Android backup.
- Reads the authenticated tenant identity and usage.
- Uses the tenant-isolated, COVENANT-governed assistant conversation API.
- Submits allowlisted HTTPS source acquisitions to the tenant evidence ledger.

The application contains no paid-model API key. Assistant inference is routed server-side through OpenRouter; the mobile app never receives the OpenRouter key.

## Build

Requirements: Android SDK 36.1, JDK 17, and Gradle 9.3.1 or newer.

```sh
gradle --no-daemon testDebugUnitTest assembleDebug
```

The debug APK is written to `app/build/outputs/apk/debug/app-debug.apk`.

## Connect to a server

1. Deploy the OMNIS backend and configure PostgreSQL migrations 001-029, including a non-owner runtime role.
2. Configure `OPENROUTER_API_KEY` and the selected `OPENROUTER_MODEL` in the backend's secret environment; do not put the key in the Android app.
3. Configure the tenant credential with the required `identity:read`, `assistant:use`, and relevant evidence permissions.
4. Make the backend reachable from the phone through a trusted HTTPS endpoint.
5. Open OMNIS, enter the HTTPS server URL and tenant credential, then select **Connect securely**.

The app rejects plain HTTP and does not bundle credentials. The credential is encrypted at rest using a per-install Android Keystore key. Clearing app data or uninstalling the app removes the local session.

## Network and trust boundaries

- The mobile HTTP client refuses redirects (including HTTPS downgrade redirects) so tenant bearer credentials cannot be replayed to a redirect target.
- A failed replacement login clears the previously stored encrypted credential and tenant-specific in-memory view state.
- Never bundle or expose the OpenRouter API key in the Android application.
- Never enter `OMNIS_API_TOKEN` (the legacy shared service token) into the mobile app.
- Use a tenant-scoped credential issued by an OMNIS tenant administrator.
- Use a valid TLS certificate and keep the backend on a private network or behind a properly configured HTTPS reverse proxy.
- Source acquisition remains subject to the server's exact-host allowlist and signing-key configuration.
- Never commit Android signing keystores, exported keystore encodings, passwords, or signing credentials. Keep release signing material outside the repository and inject it through protected CI secrets.
- The debug build uses Android's local debug-signing configuration; it is not a production release artifact.

## CI

CircleCI builds and tests this Android application using the free plan's Android build environment. See the repository's `.circleci/config.yml` and `merged/platform/CI_AND_DEPLOYMENT.md`.
