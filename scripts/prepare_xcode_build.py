#!/usr/bin/env python3
"""Trim macOS-only Swift packages before an iOS-only Xcode build.

The Apple client project contains CodeEditSourceEditor for the macOS editor.
Xcode 26 can crash while registering that package graph on a generic iOS
build.  Its transitive pins are removed together with the unused project
reference so the SFI target resolves only the packages it can compile.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

REMOVE_PIN_IDENTITIES = {
    "rearrange",
    "swift-collections",
    "swift-perception",
    "swiftlintplugin",
    "swifttreesitter",
    "textformation",
    "textstory",
    "xctest-dynamic-overlay",
}


def patch_project(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    original = text
    # Remove complete PBX objects whose comments identify the macOS-only
    # package. This also removes its build-file and product objects.
    text, object_count = re.subn(
        r"(?ms)^\t\t[0-9A-F]{24} /\*[^*\n]*CodeEditSourceEditor[^*\n]*\*/ = \{\n.*?^\t\t\};\n",
        "",
        text,
    )
    # Remove references in groups and packageReferences. They are comments in
    # the project file, so deleting the complete line is safe after the object
    # removal above.
    text = "".join(
        line for line in text.splitlines(keepends=True)
        if "CodeEditSourceEditor" not in line
    )
    if text == original:
        return 0
    path.write_text(text, encoding="utf-8")
    return object_count


def patch_resolved(path: Path) -> int:
    if not path.is_file():
        return 0
    document = json.loads(path.read_text(encoding="utf-8"))
    pins = document.get("pins")
    if not isinstance(pins, list):
        return 0
    kept = []
    removed = 0
    for pin in pins:
        identity = str(pin.get("identity", "")).lower() if isinstance(pin, dict) else ""
        if (
            identity.startswith("codeedit")
            or identity == "legacybinarycodable"
            or identity in REMOVE_PIN_IDENTITIES
        ):
            removed += 1
        else:
            kept.append(pin)
    if removed:
        document["pins"] = kept
        path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return removed


def patch_legacy_binary_codable(source: Path) -> bool:
    """Make the legacy BinaryCodable package a local package with a unique name.

    The Apple client also uses the newer BinaryCodable package. Both upstream
    manifests are named ``BinaryCodable`` even though they are different
    packages. Xcode 26.6 can crash while registering that graph. Keeping the
    legacy implementation as a local package and giving its manifest a unique
    package name preserves the ``LegacyBinaryCodable`` product while removing
    the duplicate package-name collision.
    """
    project = source / "sing-box.xcodeproj/project.pbxproj"
    package = source / "Frameworks/LegacyBinaryCodable/Package.swift"
    compatibility_package = source / "Frameworks/LegacyBinaryCodable/Package@swift-5.5.swift"
    if not project.is_file():
        return False

    project_text = project.read_text(encoding="utf-8")
    marker = 'XCRemoteSwiftPackageReference "LegacyBinaryCodable"'
    if marker not in project_text:
        return False
    if not package.is_file():
        raise SystemExit(f"LegacyBinaryCodable package is missing at {package}")

    lines = project_text.splitlines(keepends=True)
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if 'XCRemoteSwiftPackageReference "LegacyBinaryCodable"' in line
            and re.match(r"^\s*[0-9A-F]{24} /\*", line)
            and " = {" in line
        ),
        None,
    )
    if start is None:
        raise SystemExit("LegacyBinaryCodable package reference has an unexpected format")

    end = start + 1
    while end < len(lines) and not re.match(r"^\s*[0-9A-F]{24} /\*|^/\* End", lines[end]):
        end += 1
    header = lines[start]
    object_id = re.match(r"^\s*([0-9A-F]{24})", header).group(1)
    indent = re.match(r"^(\s*)", header).group(1)
    replacement = [
        f'{indent}{object_id} /* XCLocalSwiftPackageReference '
        '"Frameworks/LegacyBinaryCodable" */ = {\n',
        f'{indent}\tisa = XCLocalSwiftPackageReference;\n',
        f'{indent}\trelativePath = Frameworks/LegacyBinaryCodable;\n',
        f'{indent}}};\n',
    ]
    lines[start:end] = replacement
    project_text = "".join(lines)
    project_text = project_text.replace(
        'XCRemoteSwiftPackageReference "LegacyBinaryCodable"',
        'XCLocalSwiftPackageReference "Frameworks/LegacyBinaryCodable"',
    )
    project.write_text(project_text, encoding="utf-8")

    # Swift 5.5 and older toolchains prefer the compatibility manifest. Xcode
    # 26.5 can therefore still see the old ``BinaryCodable`` package name if
    # only Package.swift is renamed. Patch every manifest that exists.
    manifests = [package]
    if compatibility_package.is_file():
        manifests.append(compatibility_package)
    for manifest in manifests:
        manifest_text = manifest.read_text(encoding="utf-8")
        manifest_text, count = re.subn(
            r'name:\s*"BinaryCodable",',
            'name: "LegacyBinaryCodableSupport",',
            manifest_text,
            count=1,
        )
        if count == 0 and 'name: "LegacyBinaryCodableSupport"' not in manifest_text:
            raise SystemExit(f"{manifest.name} has an unexpected package name")
        manifest.write_text(manifest_text, encoding="utf-8")
    return True


def patch_swift_perception(source: Path) -> bool:
    """Use a local Perception package with a compatible Swift 6 manifest.

    Xcode 26.5 selects swift-perception's Package@swift-6.0.swift. That
    compatibility manifest still depends on xctest-dynamic-overlay, while the
    main manifest uses swift-issue-reporting. The extra package triggers the
    same Xcode package-graph crash, so keep the package local and align both
    manifests with the main dependency.
    """
    project = source / "sing-box.xcodeproj/project.pbxproj"
    package = source / "Frameworks/SwiftPerception/Package.swift"
    compatibility_package = source / "Frameworks/SwiftPerception/Package@swift-6.0.swift"
    if not project.is_file():
        return False

    project_text = project.read_text(encoding="utf-8")
    marker = 'XCRemoteSwiftPackageReference "swift-perception"'
    if marker not in project_text:
        return False
    if not package.is_file():
        raise SystemExit(f"swift-perception package is missing at {package}")

    lines = project_text.splitlines(keepends=True)
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if marker in line
            and re.match(r"^\s*[0-9A-F]{24} /\*", line)
            and " = {" in line
        ),
        None,
    )
    if start is None:
        raise SystemExit("swift-perception package reference has an unexpected format")

    end = start + 1
    while end < len(lines) and not re.match(r"^\s*[0-9A-F]{24} /\*|^/\* End", lines[end]):
        end += 1
    header = lines[start]
    object_id = re.match(r"^\s*([0-9A-F]{24})", header).group(1)
    indent = re.match(r"^(\s*)", header).group(1)
    replacement = [
        f'{indent}{object_id} /* XCLocalSwiftPackageReference '
        '"Frameworks/SwiftPerception" */ = {\n',
        f'{indent}\tisa = XCLocalSwiftPackageReference;\n',
        f'{indent}\trelativePath = Frameworks/SwiftPerception;\n',
        f'{indent}}};\n',
    ]
    lines[start:end] = replacement
    project_text = "".join(lines).replace(
        marker,
        'XCLocalSwiftPackageReference "Frameworks/SwiftPerception"',
    )
    project.write_text(project_text, encoding="utf-8")

    if compatibility_package.is_file():
        manifest_text = compatibility_package.read_text(encoding="utf-8")
        manifest_text = manifest_text.replace(
            'https://github.com/pointfreeco/xctest-dynamic-overlay',
            'https://github.com/pointfreeco/swift-issue-reporting',
        ).replace(
            'package: "xctest-dynamic-overlay"',
            'package: "swift-issue-reporting"',
        ).replace(
            'swift-issue-reporting", from: "1.13.0"',
            'swift-issue-reporting", from: "2.1.0"',
        )
        compatibility_package.write_text(manifest_text, encoding="utf-8")
    return True


def patch_service_intents(source: Path, ios_sdk: str) -> int:
    # @available guards runtime use, but Xcode 26 cannot resolve the iOS 27
    # AppIntents type. Leave all other AppIntent properties and actions intact.
    path = source / "IntentsExtension/ServiceIntents.swift"
    if int(ios_sdk.split(".")[0]) >= 27 or not path.is_file():
        return 0
    text = path.read_text(encoding="utf-8")
    patched, count = re.subn(
        r"(?m)^[ \t]*#if os\(iOS\)\n"
        r"[ \t]*@available\(iOS 27\.0, \*\)\n"
        r"[ \t]*static var allowedExecutionTargets: IntentExecutionTargets \{ \.main \}\n"
        r"[ \t]*#endif\n",
        "",
        text,
    )
    if count:
        path.write_text(patched, encoding="utf-8")
    return count


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--ios-sdk", required=True)
    args = parser.parse_args()
    source = args.source
    project = source / "sing-box.xcodeproj/project.pbxproj"
    resolved = source / "sing-box.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
    skipped_intents = patch_service_intents(source, args.ios_sdk)
    project_count = patch_project(project)
    pin_count = patch_resolved(resolved)
    legacy_patched = patch_legacy_binary_codable(source)
    perception_patched = patch_swift_perception(source)
    if "CodeEditSourceEditor" in project.read_text(encoding="utf-8"):
        raise SystemExit(f"CodeEditSourceEditor reference remains in {project}")
    print(
        "prepared iOS project: removed "
        f"{project_count} PBX objects, {pin_count} package pins, "
        f"legacy package localized={legacy_patched}, "
        f"perception package localized={perception_patched}, "
        f"iOS SDK {args.ios_sdk}: skipped {skipped_intents} iOS 27 intent declarations"
    )


if __name__ == "__main__":
    main()
