#!/usr/bin/env bash
# Run the same iPhoneOS build locally and on the macOS runner.
set -euo pipefail

version="${1:?Usage: bash scripts/build_ios.sh VERSION}"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z]+\.[0-9]+)?$ ]]; then
  echo "Unsupported sing-box version: $version" >&2
  exit 2
fi
marketing_version="${version%%-*}"
build_number=1
if [[ "$version" == *-* ]]; then build_number="${version##*.}"; fi
repo="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/sfi.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT
core="$work/sing-box"
apple="$core/clients/apple"
spm="${SFI_SWIFTPM_PATH:-$work/swiftpm}"
derived="${SFI_DERIVED_DATA:-$work/DerivedData}"
bundle_id="${SELF_SIGN_BUNDLE_ID:-io.nekohasekai.sfamt}"
app_group="${SELF_SIGN_APP_GROUP:-group.shawdoor.top}"

echo 'SFI stage: Checkout sing-box and match Apple client'
git clone --depth 1 --branch "v$version" https://github.com/SagerNet/sing-box.git "$core"
cd "$core"
git submodule update --init --depth 1 clients/apple
project="$apple/sing-box.xcodeproj/project.pbxproj"
if [[ -f cmd/internal/build_libbox/main.go ]]; then
  backend=gomobile
  grep -Fq 'Libbox.xcframework' "$project" || {
    echo "Expected a gomobile Apple client for $version" >&2
    exit 1
  }
elif [[ -f experimental/libbox/ffi.json ]]; then
  backend=sing-ffi
  # Beta tags can still pin the stable gomobile client. Never combine that
  # source with sing-ffi or blindly follow a moving branch tip.
  if ! grep -Eq 'relativePath = "?Frameworks/Libbox"?;' "$project"; then
    git -C "$apple" fetch --depth 100 origin refs/heads/dev
    revision="$(git -C "$apple" log --format='%H %s' FETCH_HEAD |
      awk -v title="Bump version $version" 'substr($0, 42) == title && !found {print $1; found=1}')"
    if [[ -z "$revision" ]]; then
      echo "No matching sing-box-for-apple dev release for $version" >&2
      exit 1
    fi
    git -C "$apple" checkout --detach "$revision"
  fi
  grep -Eq 'relativePath = "?Frameworks/Libbox"?;' "$project" || {
    echo "The Apple client for $version does not use the Libbox Swift package" >&2
    exit 1
  }
else
  echo "Unknown Libbox build layout for $version" >&2
  exit 1
fi
echo "sing-box $version ($backend) $(git rev-parse HEAD)"
echo "Apple client $(git -C "$apple" log -1 --format='%H %s')"
cd "$apple"
echo 'SFI stage: Prepare Apple client and patches'
git submodule update --init --recursive --depth 1
test -s Frameworks/Runestone/Package.swift

# Beta 8 waits for all URL tests to finish before showing any latency.
# Keep both the presentation and core patches tied to the tested sources.
if [[ "$version" == 1.15.0-beta.8 ]]; then
  git -C "$core" apply --check "$repo/patches/sfi-groups-core.patch"
  git -C "$apple" apply --check "$repo/patches/sfi-groups-apple.patch"
  git -C "$core" apply "$repo/patches/sfi-groups-core.patch"
  git -C "$apple" apply "$repo/patches/sfi-groups-apple.patch"
fi

if [[ "$version" == 1.15.0-beta.8 || "$version" == 1.14.13 ]]; then
  # Xcode 26 requires iOS 16 for conditional toolbar items. Both sidebar
  # callers already require iOS 16 or later. Keep the iOS 15 tab fallback.
  git -C "$apple" apply "$repo/patches/sfi-sidebar-availability.patch"
fi

patch="$repo/patches/sfi-import-fix.patch"
if git apply --check --whitespace=nowarn "$patch"; then
  git apply --whitespace=nowarn "$patch"
else
  python3 "$repo/scripts/patch_import_fix.py" --source "$apple"
fi
python3 "$repo/scripts/patch_trollstore_compatibility.py" --source "$apple"

# Keep the two BinaryCodable identities distinct and avoid duplicate
# Perception dependencies when Xcode registers the Swift package graph.
if [[ ! -f Frameworks/LegacyBinaryCodable/Package.swift ]]; then
  git clone --depth 1 --branch 2.0.3 https://github.com/christophhagen/LegacyBinaryCodable.git Frameworks/LegacyBinaryCodable
fi
if [[ ! -f Frameworks/SwiftPerception/Package.swift ]]; then
  git clone --depth 1 --branch 2.0.12 https://github.com/pointfreeco/swift-perception.git Frameworks/SwiftPerception
fi
python3 "$repo/scripts/prepare_xcode_build.py" --source "$apple" --ios-sdk "$(xcrun --sdk iphoneos --show-sdk-version)"

cd "$core"
export PATH="$PATH:$(go env GOPATH)/bin"
echo 'SFI stage: Compile Libbox'
go version
if [[ "$backend" == gomobile ]]; then
  make lib_install
  # A bare ios target also builds both simulator slices in gomobile.
  go run ./cmd/internal/build_libbox -target apple -platform ios/arm64
  mv Libbox.xcframework "$apple/"
else
  GOTOOLCHAIN=local make lib_apple TARGET=ios/arm64 VERSION="$version" OUT="$apple/Frameworks"
  test -s "$apple/Frameworks/Libbox/Package.swift"
  test -d "$apple/Frameworks/Libbox/CLibbox.xcframework"
fi

cd "$apple"
xcodebuild -version
args=(-project sing-box.xcodeproj -scheme SFI -destination 'generic/platform=iOS'
      -configuration Release -derivedDataPath "$derived" -clonedSourcePackagesDirPath "$spm"
      -skipPackagePluginValidation -skipMacroValidation)
echo 'SFI stage: Resolve Swift packages'
# Retry SwiftPM in place so an interrupted clone does not rebuild Libbox.
for attempt in 1 2 3; do
  if xcodebuild -resolvePackageDependencies "${args[@]}" -disablePackageRepositoryCache -skipPackageUpdates; then
    break
  fi
  if [[ "$attempt" == 3 ]]; then
    echo "Swift package resolution failed after $attempt attempts" >&2
    exit 1
  fi
  echo "Swift package resolution failed on attempt $attempt, retrying in $((attempt * 10))s" >&2
  sleep "$((attempt * 10))"
done
echo 'SFI stage: Compile SFI for iPhone'
echo "Build host: macOS $(uname -m), destination: generic iOS"
# Let Xcode choose architectures per target. Swift macros run on the Mac
# (x86_64 on Intel), while the app and VPN extension run on arm64 iPhones.
xcodebuild "${args[@]}" -sdk iphoneos -disableAutomaticPackageResolution build \
  STRIP_INSTALLED_PRODUCT=NO \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" \
  PROVISIONING_PROFILE_SPECIFIER="" COMPILER_INDEX_STORE_ENABLE=NO \
  SWIFT_SERIALIZE_DEBUGGING_OPTIONS=NO MARKETING_VERSION="$marketing_version" \
  CURRENT_PROJECT_VERSION="$build_number"

echo 'SFI stage: Check main and VPN bundle versions and architectures'
app="$derived/Build/Products/Release-iphoneos/sing-box.app"
for bundle in "$app" "$app/PlugIns/Extension.appex"; do
  if [[ "$(plutil -extract CFBundleShortVersionString raw -o - "$bundle/Info.plist")" != "$marketing_version" ||
        "$(plutil -extract CFBundleVersion raw -o - "$bundle/Info.plist")" != "$build_number" ]]; then
    echo "Wrong bundle version for $bundle, expected $marketing_version ($build_number)" >&2
    exit 1
  fi
  executable="$(plutil -extract CFBundleExecutable raw -o - "$bundle/Info.plist")"
  architectures="$(xcrun lipo -archs "$bundle/$executable")"
  echo "$executable architectures: $architectures"
  if [[ " $architectures " != *" arm64 "* ]]; then
    echo "Missing arm64 architecture in $bundle/$executable" >&2
    exit 1
  fi
done
ipa="$repo/dist/sing-box-$version-self-sign.ipa"
echo 'SFI stage: Package and sign IPA'
python3 "$repo/scripts/package_self_sign_ipa.py" package --app "$app" --output "$ipa" \
  --bundle-id "$bundle_id" --app-group "$app_group" --adhoc-sign
echo 'SFI stage: Verify IPA signature and entitlements'
python3 "$repo/scripts/package_self_sign_ipa.py" verify --ipa "$ipa" \
  --bundle-id "$bundle_id" --app-group "$app_group" --allow-adhoc-sign
echo 'SFI stage: Verify SHA-256 checksum'
(cd "$repo/dist" && shasum -a 256 "${ipa##*/}" > SHA256SUMS && shasum -c SHA256SUMS)
