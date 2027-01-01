#!/usr/bin/env python3
"""Make the iOS build launchable when an installer omits App Group access.

LCSign supplies the configured App Group entitlement. TrollStore installations
can omit it, so the upstream force unwrap in FilePath would terminate before
the first screen. The app still uses the App Group whenever it is available.
"""

from __future__ import annotations

import argparse
from pathlib import Path


OLD = """    private static let defaultSharedDirectory: URL! = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: groupName)

    #if os(iOS)
        public static let sharedDirectory = defaultSharedDirectory!
"""

NEW = """    private static let candidateGroupNames: [String] = {
        var candidates = [groupName]
        let bundleIDGroup = \"group.\\(packageName)\"
        if !candidates.contains(bundleIDGroup) {
            candidates.append(bundleIDGroup)
        }
        let upstreamGroup = \"group.io.nekohasekai.sfamt\"
        if !candidates.contains(upstreamGroup) {
            candidates.append(upstreamGroup)
        }
        return candidates
    }()

    private static let fallbackDirectory: URL = {
        let fileManager = FileManager.default
        if let url = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first {
            return url.appendingPathComponent(packageName, isDirectory: true)
        }
        if let url = fileManager.urls(for: .documentDirectory, in: .userDomainMask).first {
            return url.appendingPathComponent(packageName, isDirectory: true)
        }
        return URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent(packageName, isDirectory: true)
    }()

    private static let defaultSharedDirectory: URL = {
        let fileManager = FileManager.default
        for candidate in candidateGroupNames {
            if let url = fileManager.containerURL(forSecurityApplicationGroupIdentifier: candidate) {
                return url
            }
        }
        return fallbackDirectory
    }()

    #if os(iOS)
        // TrollStore may install the same IPA without an application-groups
        // entitlement. Keep the app launchable and use its private container
        // until a signing profile supplies one of the candidate groups.
        public static let sharedDirectory = defaultSharedDirectory
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    path = args.source / "Library" / "Shared" / "FilePath.swift"
    text = path.read_text(encoding="utf-8")
    if "private static let candidateGroupNames" in text:
        print(f"compatibility patch already present: {path}")
        return
    if OLD not in text:
        raise SystemExit(f"unexpected FilePath.swift layout: {path}")
    path.write_text(text.replace(OLD, NEW, 1), encoding="utf-8")
    print(f"patched {path}")


if __name__ == "__main__":
    main()
