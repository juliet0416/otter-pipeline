#!/usr/bin/env bash
set -euo pipefail

variant="${HUIXIN_MAC_VARIANT:-test}"
case "$variant" in
  test)
    app_name=huixin_test_ottermind
    app_id=com.ottermind.huixin.test
    origin=https://test.ottermind.cn
    scheme=ottermind-huixin-test
    helper_name='OtterDrive Test'
    ;;
  production)
    app_name=汇芯ottermind
    app_id=com.ottermind.enterprise.huixin
    origin=https://huixin.ottermind.cn
    scheme=ottermind
    helper_name=OtterDrive
    ;;
  *) echo "Invalid Huixin Mac installer variant: $variant" >&2; exit 1 ;;
esac
arch="${HUIXIN_ARCH:-arm64}"
case "$arch" in
  arm64) native_arch=arm64 ;;
  x64) native_arch=x86_64 ;;
  *) echo "Invalid Huixin Mac architecture: $arch" >&2; exit 1 ;;
esac
installer="apps/desktop/dist/$app_name-${HUIXIN_VERSION}-$arch.dmg"
test -s "$installer"
mount="$(mktemp -d "$RUNNER_TEMP/huixin-installer.XXXXXX")"
trap 'hdiutil detach "$mount" >/dev/null 2>&1 || true; rmdir "$mount"' EXIT
hdiutil attach -readonly -nobrowse -mountpoint "$mount" "$installer" >/dev/null
app="$mount/$app_name.app"
helper="$app/Contents/Helpers/$helper_name.app"
if [[ "$variant" == test && ! -d "$helper" ]]; then
  helper="$app/Contents/Helpers/OtterDrive.app"
fi
extension="$helper/Contents/PlugIns/OtterDriveFileProvider.appex"
host_id="$app_id.drive-host"

verify_signature() {
  local path="$1" signature
  codesign --verify --strict "$path"
  signature="$(codesign --display --verbose=4 "$path" 2>&1)"
  grep -Fxq "TeamIdentifier=$APPLE_TEAM_ID" <<< "$signature"
  grep -q '^Authority=Developer ID Application:' <<< "$signature"
}

verify_signature "$installer"
codesign --verify --strict --deep "$app"
for bundle in "$app" "$helper" "$extension"; do
  verify_signature "$bundle"
  executable="$(plutil -extract CFBundleExecutable raw -o - "$bundle/Contents/Info.plist")"
  test "$(lipo -archs "$bundle/Contents/MacOS/$executable")" = "$native_arch"
done
test "$(plutil -extract CFBundleIdentifier raw -o - "$helper/Contents/Info.plist")" = "$host_id"
test "$(plutil -extract CFBundleIdentifier raw -o - "$extension/Contents/Info.plist")" = "$host_id.file-provider"
test "$(plutil -extract CFBundleIdentifier raw -o - "$app/Contents/Info.plist")" = "$app_id"
test "$(plutil -extract CFBundleShortVersionString raw -o - "$app/Contents/Info.plist")" = "$HUIXIN_VERSION"
test "$(plutil -extract CFBundleURLTypes json -o - "$app/Contents/Info.plist" | jq -r '.[].CFBundleURLSchemes[]')" = "$scheme"
if [[ "$variant" == production ]]; then
  test "$(plutil -extract CFBundleDisplayName raw -o - "$app/Contents/Info.plist")" = "$app_name"
  test "$(plutil -extract CFBundleDisplayName raw -o - "$helper/Contents/Info.plist")" = "$helper_name"
  test "$(plutil -extract CFBundleDisplayName raw -o - "$extension/Contents/Info.plist")" = "$helper_name"
fi
update_config="$app/Contents/Resources/app-update.yml"
if [[ "$variant" == production && -f "$update_config" ]]; then
  grep -Fxq 'provider: generic' "$update_config"
  grep -Fxq 'url: https://huixi-dowload.oss-cn-beijing.aliyuncs.com/electron/releases/latest' "$update_config"
  grep -Fxq 'channel: latest' "$update_config"
  grep -Fxq 'updaterCacheDirName: ottermind-huixin-updater' "$update_config"
else
  test ! -e "$update_config"
fi

# Let Security.framework decode the signed entitlements on both XML and DER builds.
swift - "$APPLE_TEAM_ID.$host_id" "$helper" "$extension" <<'SWIFT'
import Foundation
import Security

let group = CommandLine.arguments[1]
for path in CommandLine.arguments.dropFirst(2) {
    var code: SecStaticCode?
    let url = URL(fileURLWithPath: path) as CFURL
    guard SecStaticCodeCreateWithPath(url, [], &code) == errSecSuccess, let code else { exit(1) }
    var information: CFDictionary?
    guard SecCodeCopySigningInformation(code, SecCSFlags(rawValue: kSecCSSigningInformation), &information) == errSecSuccess,
          let info = information as? [String: Any],
          let entitlements = info[kSecCodeInfoEntitlementsDict as String] as? [String: Any],
          let groups = entitlements["keychain-access-groups"] as? [String], groups.contains(group) else {
        fputs("Invalid shared keychain entitlement for \(path)\n", stderr)
        exit(1)
    }
}
SWIFT

node --input-type=commonjs - "$app/Contents/Resources/app.asar" "$origin" "$scheme" "$variant" <<'NODE'
const assert = require('node:assert/strict');
const asar = require('@electron/asar');
const [archive, origin, scheme, variant] = process.argv.slice(2);
const pkg = JSON.parse(asar.extractFile(archive, 'package.json'));
const main = asar.extractFile(archive, pkg.main.replace(/^\.\//, '')).toString('utf8');
assert(main.includes(origin), 'Packaged main process must target the expected Huixin server');
assert(main.includes(scheme), 'Packaged main process must use the expected desktop protocol');
if (variant === 'production') {
  assert(main.includes('ottermind-huixin'), 'Huixin production must have its own local profile');
  assert(!main.includes('https://test.ottermind.cn'), 'Huixin production must not embed the Huixin test origin');
}
NODE

if [[ "${1:-}" == --archive-notarized-update ]]; then
  test "$variant" = production
  test -s "$update_config"
  xcrun stapler validate "$installer"
  archive_dir="$(mktemp -d "$RUNNER_TEMP/huixin-update.XXXXXX")"
  trap 'hdiutil detach "$mount" >/dev/null 2>&1 || true; rmdir "$mount"; rm -rf -- "$archive_dir"' EXIT
  update_app="$archive_dir/$app_name.app"
  archive="apps/desktop/dist/huixin_ottermind-${HUIXIN_VERSION}-${arch}-mac.zip"
  ditto "$app" "$update_app"
  xcrun stapler staple "$update_app"
  ditto -c -k --sequesterRsrc --keepParent "$update_app" "$archive"
  ditto -x -k "$archive" "$archive_dir/verified"
  archived_app="$archive_dir/verified/$app_name.app"
  codesign --verify --strict --deep "$archived_app"
  xcrun stapler validate "$archived_app"
fi
