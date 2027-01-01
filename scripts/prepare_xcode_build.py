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
    "swifttreesitter",
    "textformation",
    "textstory",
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
        if identity.startswith("codeedit") or identity in REMOVE_PIN_IDENTITIES:
            removed += 1
        else:
            kept.append(pin)
    if removed:
        document["pins"] = kept
        path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\\n", encoding="utf-8")
    return removed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    source = args.source
    project = source / "sing-box.xcodeproj/project.pbxproj"
    resolved = source / "sing-box.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
    project_count = patch_project(project)
    pin_count = patch_resolved(resolved)
    if "CodeEditSourceEditor" in project.read_text(encoding="utf-8"):
        raise SystemExit(f"CodeEditSourceEditor reference remains in {project}")
    print(f"prepared iOS project: removed {project_count} PBX objects and {pin_count} package pins")


if __name__ == "__main__":
    main()
