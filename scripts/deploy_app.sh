#!/usr/bin/env bash
# Automatically builds a new release APK, increments the build number,
# and updates the OTA update configurations.

set -e

if [ -z "$1" ]; then
  echo "Usage: ./scripts/deploy_app.sh \"Your changelog message here\""
  exit 1
fi

CHANGELOG="$1"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_DIR="$PROJECT_ROOT/app"
CORTEX_DIR="$PROJECT_ROOT/.cortex"
VERSION_FILE="$CORTEX_DIR/app_version.json"

echo "🚀 Starting App Deployment..."

# 1. Read current build number from app_version.json
if [ -f "$VERSION_FILE" ]; then
  CURRENT_BUILD=$(grep -o '"build_number": *[0-9]*' "$VERSION_FILE" | grep -o '[0-9]*')
  if [ -z "$CURRENT_BUILD" ]; then
    CURRENT_BUILD=1
  fi
else
  CURRENT_BUILD=1
fi

NEW_BUILD=$((CURRENT_BUILD + 1))
echo "📦 Will bump build number: $CURRENT_BUILD -> $NEW_BUILD (after successful build)"

# 2. Auto-accept Android SDK licenses (prevent build failures)
ANDROID_SDK="${ANDROID_HOME:-/opt/homebrew/Caskroom/android-platform-tools/33.0.3}"
if [ -d "$ANDROID_SDK" ]; then
  mkdir -p "$ANDROID_SDK/licenses"
  echo -e "\n24333f8a63b6825ea9c5514f83c2829b004d1fee" > "$ANDROID_SDK/licenses/android-sdk-license" 2>/dev/null || true
  echo -e "\n84831b9409646a918e30573bab4c9c91346d8abd" > "$ANDROID_SDK/licenses/android-sdk-preview-license" 2>/dev/null || true
  echo -e "\ne9acab5b5fbb560a72797801ee36bb05c0e434b7" > "$ANDROID_SDK/licenses/android-googletv-license" 2>/dev/null || true
  echo -e "\n8933bad161af4178b1185d1a37fbf41ea5269c55\nd56f5187479451eabf01fb78af6dfcb131a6481e\n24333f8a63b6825ea9c5514f83c2829b004d1fee" > "$ANDROID_SDK/licenses/android-sdk-arm-dbt-license" 2>/dev/null || true
fi

# 3. Update pubspec.yaml version with NEW build number (needed for Flutter build)
sed -i '' "s/version: 1.0.0+[0-9]*/version: 1.0.0+$NEW_BUILD/" "$APP_DIR/pubspec.yaml"

# 4. Build the Flutter APK
echo "🔨 Compiling Flutter Release APK..."
cd "$APP_DIR"
if ! flutter build apk --release; then
  echo "❌ Build failed! Version number NOT bumped (still at $CURRENT_BUILD)."
  # Revert pubspec.yaml
  sed -i '' "s/version: 1.0.0+[0-9]*/version: 1.0.0+$CURRENT_BUILD/" "$APP_DIR/pubspec.yaml"
  exit 1
fi

# 5. Build succeeded — NOW bump version in app_version.json
cat > "$VERSION_FILE" <<EOF
{
  "version": "1.0.0",
  "build_number": $NEW_BUILD,
  "changelog": "$CHANGELOG"
}
EOF

echo "✅ Deployment complete!"
echo "📱 The App will now notify users to OTA update to Build $NEW_BUILD via Tailscale upon next launch."

