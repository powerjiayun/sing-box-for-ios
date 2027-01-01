#!/usr/bin/env python3
"""Prepare and verify an iOS IPA for on-device re-signing.

The package can carry a minimal ad-hoc signature. A re-signing tool can
replace the signatures and embed the user's provisioning profile.
The app metadata is made consistent with the bundle ID and App Group that the
signing profile is expected to use.
"""
from __future__ import annotations

import argparse
import plistlib
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Iterable

DEFAULT_BUNDLE_ID = "io.nekohasekai.sfamt"
DEFAULT_APP_GROUP = "group.shawdoor.top"
VPN_POINT = "com.apple.networkextension.packet-tunnel"


def die(message: str) -> None:
    raise SystemExit(f"error: {message}")


def validate_identifier(value: str, label: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", value):
        die(f"{label} must be a concrete dot-separated identifier: {value!r}")
    if "*" in value:
        die(f"{label} cannot contain a wildcard")
    return value


def load_plist(path: Path) -> dict[str, Any]:
    try:
        value = plistlib.loads(path.read_bytes())
    except Exception as exc:
        die(f"cannot read plist {path}: {exc}")
    if not isinstance(value, dict):
        die(f"plist is not a dictionary: {path}")
    return value


def replace_strings(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [replace_strings(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: replace_strings(item, old, new) for key, item in value.items()}
    return value


def json_document_type(bundle_id: str) -> dict[str, Any]:
    return {
        "CFBundleTypeName": "sing-box JSON Configuration",
        "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Alternate",
        "LSItemContentTypes": ["public.json", f"{bundle_id}.jsonc"],
    }


def jsonc_type(bundle_id: str) -> dict[str, Any]:
    return {
        "UTTypeIdentifier": f"{bundle_id}.jsonc",
        "UTTypeDescription": "JSON with Comments",
        "UTTypeConformsTo": ["public.text"],
        "UTTypeTagSpecification": {"public.filename-extension": ["jsonc"]},
    }


def patch_info(path: Path, bundle_id: str, app_group: str, *, extension: bool) -> None:
    info = load_plist(path)
    old_bundle_id = info.get("CFBundleIdentifier")
    if isinstance(old_bundle_id, str) and old_bundle_id:
        info = replace_strings(info, old_bundle_id, bundle_id)

    info["CFBundleIdentifier"] = bundle_id + (".extension" if extension else "")
    info["BasePackageIdentifier"] = bundle_id
    info["AppGroupIdentifier"] = app_group
    # The self-signing profile normally does not contain the upstream iCloud
    # container. Keeping the declaration makes the app request a mismatched
    # container after re-signing and can prevent launch.
    info.pop("NSUbiquitousContainers", None)

    if not extension:
        info["UIFileSharingEnabled"] = True
        info["LSSupportsOpeningDocumentsInPlace"] = True

        document_types = info.setdefault("CFBundleDocumentTypes", [])
        if not isinstance(document_types, list):
            die(f"CFBundleDocumentTypes is not an array: {path}")
        document_types[:] = [
            item for item in document_types
            if not isinstance(item, dict)
            or not any(content_type in {"public.json", f"{bundle_id}.jsonc"}
                       for content_type in item.get("LSItemContentTypes", []))
        ]
        document_types.append(json_document_type(bundle_id))

        imported_types = info.setdefault("UTImportedTypeDeclarations", [])
        if not isinstance(imported_types, list):
            die(f"UTImportedTypeDeclarations is not an array: {path}")
        imported_types[:] = [
            item for item in imported_types
            if not isinstance(item, dict) or item.get("UTTypeIdentifier") != f"{bundle_id}.jsonc"
        ]
        imported_types.append(jsonc_type(bundle_id))

    path.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY, sort_keys=False))


def remove_stale_signatures(root: Path) -> None:
    for path in sorted(root.rglob("_CodeSignature"), key=lambda item: len(item.parts), reverse=True):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()
    for path in root.rglob("embedded.mobileprovision"):
        if path.is_file() or path.is_symlink():
            path.unlink()

    # The signature directory is only the resource seal.  Apple also stores a
    # CodeDirectory and the original entitlements inside every Mach-O file.
    # Leaving those blobs behind makes an IPA look unsigned while LCSign can
    # still inherit an invalid or mismatched entitlement set.  In particular,
    # an ignored application-groups entitlement makes
    # containerURL(forSecurityApplicationGroupIdentifier:) return nil and the
    # app crashes when it first touches its shared directory.
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            file_type = subprocess.run(
                ["file", "-b", str(path)],
                check=False,
                capture_output=True,
                text=True,
            ).stdout
        except OSError:
            continue
        if "Mach-O" not in file_type:
            continue
        subprocess.run(
            ["codesign", "--remove-signature", str(path)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def extension_point(path: Path) -> str | None:
    try:
        return load_plist(path / "Info.plist").get("NSExtension", {}).get("NSExtensionPointIdentifier")
    except SystemExit:
        raise
    except Exception:
        return None


def verify_no_embedded_signatures(root: Path) -> None:
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        file_type = subprocess.run(
            ["file", "-b", str(path)],
            check=False,
            capture_output=True,
            text=True,
        ).stdout
        if "Mach-O" not in file_type:
            continue
        result = subprocess.run(
            ["codesign", "-d", str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
        if "CodeDirectory" in result.stdout or "CodeDirectory" in result.stderr:
            die(f"unsigned output still contains an embedded signature: {path}")


def keep_vpn_extension(app: Path) -> Path:
    extensions = sorted(path for path in app.rglob("*.appex") if path.is_dir())
    vpn_extensions = [path for path in extensions if extension_point(path) == VPN_POINT]
    if len(vpn_extensions) != 1:
        die(f"expected exactly one packet-tunnel extension, found {len(vpn_extensions)}")
    keep = vpn_extensions[0]
    for path in extensions:
        if path != keep:
            shutil.rmtree(path)
    if keep.parent.name not in {"PlugIns", "Extensions"}:
        die(f"packet-tunnel extension is outside PlugIns/Extensions: {keep}")
    return keep


def copy_app(app: Path, destination: Path) -> None:
    if not app.is_dir() or app.suffix != ".app":
        die(f"app bundle not found: {app}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(app, destination, symlinks=True)
    remove_stale_signatures(destination)


def _write_entitlements(path: Path, app_group: str) -> None:
    path.write_bytes(plistlib.dumps({
        "com.apple.developer.networking.networkextension": ["packet-tunnel-provider"],
        "com.apple.security.application-groups": [app_group],
    }, fmt=plistlib.FMT_XML, sort_keys=False))


def _is_macho(path: Path) -> bool:
    return "Mach-O" in subprocess.run(
        ["file", "-b", str(path)],
        check=False,
        capture_output=True,
        text=True,
    ).stdout


def sign_adhoc(app: Path, app_group: str) -> None:
    """Add a minimal ad-hoc signature that TrollStore can preserve.

    LCSign replaces this signature with the user's provisioning profile. The
    entitlements intentionally contain only the packet-tunnel and App Group
    permissions required by the reduced VPN bundle.
    """
    extension = keep_vpn_extension(app)
    with tempfile.TemporaryDirectory(prefix="sing-box-adhoc-entitlements-") as temporary:
        entitlements = Path(temporary) / "entitlements.plist"
        _write_entitlements(entitlements, app_group)

        binaries = [
            path for path in app.rglob("*")
            if path.is_file() and not path.is_symlink() and _is_macho(path)
        ]
        for path in sorted(binaries, key=lambda item: len(item.parts), reverse=True):
            subprocess.run(
                ["codesign", "--force", "--sign", "-", "--timestamp=none", str(path)],
                check=True,
                stdout=subprocess.DEVNULL,
            )

        for bundle in (extension, app):
            subprocess.run(
                [
                    "codesign", "--force", "--sign", "-", "--timestamp=none",
                    "--entitlements", str(entitlements), str(bundle),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )


def verify_adhoc_signature(app: Path, app_group: str) -> None:
    result = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        die(f"ad-hoc signature verification failed: {result.stderr.strip()}")
    for bundle in (app, *app.rglob("*.appex")):
        result = subprocess.run(
            ["codesign", "-d", "--entitlements", "-", "--xml", str(bundle)],
            capture_output=True,
            check=True,
        )
        entitlements = plistlib.loads(result.stdout)
        if entitlements.get("com.apple.security.application-groups") != [app_group]:
            die(f"{bundle.name} signature has an unexpected App Group")
        if entitlements.get("com.apple.developer.networking.networkextension") != ["packet-tunnel-provider"]:
            die(f"{bundle.name} signature lacks the packet tunnel provider entitlement")


def zip_payload(work: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = work / "package.ipa"
    try:
        subprocess.run(
            ["zip", "-qryy", str(temporary), "Payload"],
            cwd=work,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted((work / "Payload").rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(work))
    temporary.replace(output)


def package(app: Path, output: Path, bundle_id: str, app_group: str, *, adhoc_sign: bool = False) -> None:
    bundle_id = validate_identifier(bundle_id, "bundle ID")
    app_group = validate_identifier(app_group, "App Group")
    with tempfile.TemporaryDirectory(prefix="sing-box-self-sign-") as temporary:
        work = Path(temporary)
        copied_app = work / "Payload" / app.name
        copy_app(app, copied_app)
        extension = keep_vpn_extension(copied_app)
        patch_info(copied_app / "Info.plist", bundle_id, app_group, extension=False)
        patch_info(extension / "Info.plist", bundle_id, app_group, extension=True)
        remove_stale_signatures(copied_app)
        if adhoc_sign:
            sign_adhoc(copied_app, app_group)
        zip_payload(work, output)
    verify(output, bundle_id, app_group, allow_adhoc=adhoc_sign)


def payload_app_name(names: Iterable[str]) -> str:
    apps = sorted({name.split("/", 2)[1] for name in names if name.startswith("Payload/") and "/" in name})
    apps = [name for name in apps if name.endswith(".app")]
    if len(apps) != 1:
        die(f"expected one Payload app, found {apps}")
    return apps[0]


def verify(ipa: Path, bundle_id: str, app_group: str, *, allow_adhoc: bool = False) -> None:
    bundle_id = validate_identifier(bundle_id, "bundle ID")
    app_group = validate_identifier(app_group, "App Group")
    if not ipa.is_file():
        die(f"IPA not found: {ipa}")
    with zipfile.ZipFile(ipa) as archive:
        if archive.testzip() is not None:
            die(f"corrupt ZIP archive: {ipa}")
        names = archive.namelist()
        app_name = payload_app_name(names)
        if any(name.endswith("embedded.mobileprovision") for name in names):
            die("output still contains a provisioning profile")
        forbidden = [name for name in names if "/_CodeSignature/" in name]
        if forbidden and not allow_adhoc:
            die(f"unsigned output contains stale signatures: {forbidden[:3]}")
        with tempfile.TemporaryDirectory(prefix="sing-box-self-sign-verify-") as temporary:
            root = Path(temporary)
            archive.extractall(root)
            app = root / "Payload" / app_name
            if allow_adhoc:
                verify_adhoc_signature(app, app_group)
            else:
                verify_no_embedded_signatures(app)
            info = load_plist(app / "Info.plist")
            if info.get("CFBundleIdentifier") != bundle_id:
                die("main bundle ID does not match requested bundle ID")
            if info.get("BasePackageIdentifier") != bundle_id:
                die("main BasePackageIdentifier does not match requested bundle ID")
            if info.get("AppGroupIdentifier") != app_group:
                die("main AppGroupIdentifier does not match requested App Group")
            if info.get("UIFileSharingEnabled") is not True or info.get("LSSupportsOpeningDocumentsInPlace") is not True:
                die("Documents file sharing is not enabled")
            if "NSUbiquitousContainers" in info:
                die("iCloud container declaration was not removed")
            document_types = info.get("CFBundleDocumentTypes", [])
            content_types = {
                item
                for entry in document_types
                if isinstance(entry, dict)
                for item in entry.get("LSItemContentTypes", [])
            }
            if not {"public.json", f"{bundle_id}.jsonc"}.issubset(content_types):
                die("JSON and JSONC document types are not registered")
            extensions = sorted(path for path in app.rglob("*.appex") if path.is_dir())
            if len(extensions) != 1:
                die(f"expected one extension, found {[path.name for path in extensions]}")
            extension_info = load_plist(extensions[0] / "Info.plist")
            if extension_info.get("CFBundleIdentifier") != f"{bundle_id}.extension":
                die("VPN extension bundle ID does not match")
            if extension_info.get("BasePackageIdentifier") != bundle_id or extension_info.get("AppGroupIdentifier") != app_group:
                die("VPN extension identifiers do not match")
            if extension_info.get("NSExtension", {}).get("NSExtensionPointIdentifier") != VPN_POINT:
                die("remaining extension is not a packet tunnel")
            if "NSUbiquitousContainers" in extension_info:
                die("VPN extension still declares an iCloud container")
    print(f"verified {ipa} ({ipa.stat().st_size} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    package_parser = subparsers.add_parser("package")
    package_parser.add_argument("--app", type=Path, required=True)
    package_parser.add_argument("--output", type=Path, required=True)
    package_parser.add_argument("--bundle-id", default=DEFAULT_BUNDLE_ID)
    package_parser.add_argument("--app-group", default=DEFAULT_APP_GROUP)
    package_parser.add_argument("--adhoc-sign", action="store_true")
    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("--ipa", type=Path, required=True)
    verify_parser.add_argument("--bundle-id", default=DEFAULT_BUNDLE_ID)
    verify_parser.add_argument("--app-group", default=DEFAULT_APP_GROUP)
    verify_parser.add_argument("--allow-adhoc-sign", action="store_true")
    args = parser.parse_args()
    if args.command == "package":
        package(args.app, args.output, args.bundle_id, args.app_group, adhoc_sign=args.adhoc_sign)
    else:
        verify(args.ipa, args.bundle_id, args.app_group, allow_adhoc=args.allow_adhoc_sign)


if __name__ == "__main__":
    main()
