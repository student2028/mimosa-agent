# Mimosa App

This directory contains the Flutter client for Mimosa. The app talks to a running Mimosa backend over HTTP and SSE.

## Prerequisites

- Flutter SDK 3.11+
- Xcode for iOS/macOS builds
- Android Studio or Android SDK for Android builds
- A running Mimosa backend

## Start the Backend First

From the repository root:

```bash
cp .env.example .env
./start.sh
```

Confirm the backend is reachable in a browser at [http://127.0.0.1:8000](http://127.0.0.1:8000).

Then, from the repository root, fetch the API token:

```bash
cat .cortex/auth_token
```

## Install App Dependencies

From this `app/` directory:

```bash
flutter pub get
```

## Run the App

Examples:

```bash
flutter run -d macos
flutter run -d ios
flutter run -d android
```

## Configure the App

On first launch, open the app settings and configure:

- `后端地址`
- `认证令牌`

Recommended backend URLs:

- Same machine desktop build: `http://127.0.0.1:8000`
- Android emulator: `http://10.0.2.2:8000`
- iOS simulator: `http://127.0.0.1:8000`
- Physical device on the same LAN: `http://<your-computer-ip>:8000`

The token should be the value from `.cortex/auth_token` or your custom `CORTEX_API_KEY`.

## Notes

- **No group chat / arena UI**: Multi-agent rooms (`/v1/arenas`, swarm) were removed from the backend and clients. The app only supports single-agent chat, agent profiles, and user schedules (`/v1/schedules` on the **日程** tab).
- The Flutter app does not auto-fetch the token from `/v1/auth/token` on remote devices.
- If the app can open the server but file previews or streamed responses fail, the backend URL is usually wrong for that device.
- The app persists the backend URL and token in local `SharedPreferences`.

## Tests

```bash
flutter test
```
