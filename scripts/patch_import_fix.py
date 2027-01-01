#!/usr/bin/env python3
"""Apply the verified JSON/JSONC ImportFix to the Apple client submodule."""
from __future__ import annotations

import argparse
import plistlib
from pathlib import Path


def patch_url_helpers(root: Path) -> None:
    path = root / "Library/Shared/URL+SecurityScopedAccess.swift"
    text = path.read_text(encoding="utf-8")
    if "var isJSONProfile" in text:
        return
    helper = r'''public extension URL {
    var isJSONProfile: Bool {
        isFileURL && ["json", "jsonc"].contains(pathExtension.lowercased())
    }

    func readProfileData() throws -> Data {
        guard isFileURL else { throw CocoaError(.fileReadUnsupportedScheme) }
        return try withSecurityScopedAccess {
            var coordinationError: NSError?
            var result: Result<Data, Error>?
            NSFileCoordinator().coordinate(readingItemAt: self, options: [], error: &coordinationError) { url in
                result = Result { try Data(contentsOf: url) }
            }
            if let coordinationError { throw coordinationError }
            guard let result else { throw CocoaError(.fileReadUnknown) }
            return try result.get()
        }
    }

    func readJSONProfile() throws -> String {
        guard isJSONProfile else { throw CocoaError(.fileReadUnsupportedScheme, userInfo: [
            NSLocalizedDescriptionKey: String(localized: "Choose a .json or .jsonc configuration file."),
        ]) }
        let data = try readProfileData()
        let encoding: String.Encoding
        if data.starts(with: [0xFF, 0xFE, 0, 0]) || data.starts(with: [0, 0, 0xFE, 0xFF]) {
            encoding = .utf32
        } else if data.starts(with: [0xFF, 0xFE]) || data.starts(with: [0xFE, 0xFF]) {
            encoding = .utf16
        } else {
            encoding = .utf8
        }
        guard var text = String(data: data, encoding: encoding) else {
            throw CocoaError(.fileReadInapplicableStringEncoding)
        }
        if text.first == "\u{FEFF}" { text.removeFirst() }
        return text
    }
}

'''
    marker = "public extension URL {\n"
    if marker not in text:
        raise SystemExit(f"URL extension marker not found: {path}")
    path.write_text(text.replace(marker, helper + marker, 1), encoding="utf-8")


def patch_new_profile_view(root: Path) -> None:
    path = root / "ApplicationLibrary/Views/Profile/NewProfileView.swift"
    text = path.read_text(encoding="utf-8")
    old = '''    public struct LocalImportRequest: Hashable, Identifiable {
        public var id: String {
            fileURL.absoluteString
        }

        public let name: String
        public let fileURL: URL

        public init(name: String, fileURL: URL) {
            self.name = name
            self.fileURL = fileURL
        }
    }
'''
    new = '''    public struct LocalImportRequest: Identifiable, Sendable {
        public let id = UUID()
        public let name: String
        public let fileURL: URL
        let content: String

        public static func read(_ url: URL) async throws -> Self {
            let content = try await BlockingIO.run { try url.readJSONProfile() }
            return Self(name: url.deletingPathExtension().lastPathComponent, fileURL: url, content: content)
        }
    }
'''
    if "public struct LocalImportRequest: Identifiable, Sendable" not in text:
        if old not in text:
            raise SystemExit(f"LocalImportRequest context not found: {path}")
        text = text.replace(old, new, 1)
    text = text.replace(
        "if let fileURL = viewModel.fileURL {\n                                    Button(fileURL.fileName)",
        "if let fileURL = viewModel.localImportRequest?.fileURL {\n                                    Button(fileURL.lastPathComponent)",
        1,
    )
    text = text.replace(".disabled(viewModel.isSaving)", ".disabled(viewModel.isSaving || viewModel.isReading)")
    text = text.replace("allowedContentTypes: [.json]", "allowedContentTypes: [.data]")
    old_selection = '''                    if !urls.isEmpty {
                        viewModel.fileURL = urls[0]
                    }
'''
    new_selection = '''                    if let url = urls.first {
                        Task { await viewModel.selectFile(url) }
                    }
'''
    if "viewModel.fileURL = urls[0]" in text:
        # Newer upstream revisions use a slightly different indentation in
        # the iOS importer. Keep this replacement broad enough for both forms.
        text = text.replace("viewModel.fileURL = urls[0]", "Task { await viewModel.selectFile(urls[0]) }")
    elif old_selection in text:
        text = text.replace(old_selection, new_selection)
    else:
        raise SystemExit(f"file selection context not found: {path}")

    old_profile_types = '''        var options = [FormPickerOption(ProfileType.local, String(localized: "Local"))]
        #if !os(tvOS)
            options.append(FormPickerOption(ProfileType.icloud, String(localized: "iCloud")))
        #endif
'''
    new_profile_types = '''        var options = [FormPickerOption(ProfileType.local, String(localized: "Local"))]
        #if os(iOS)
            if Bundle.main.object(forInfoDictionaryKey: "NSUbiquitousContainers") != nil {
                options.append(FormPickerOption(ProfileType.icloud, String(localized: "iCloud")))
            }
        #elseif !os(tvOS)
            options.append(FormPickerOption(ProfileType.icloud, String(localized: "iCloud")))
        #endif
'''
    if old_profile_types in text:
        text = text.replace(old_profile_types, new_profile_types, 1)
    path.write_text(text, encoding="utf-8")


def patch_new_profile_model(root: Path) -> None:
    path = root / "ApplicationLibrary/Views/Profile/NewProfileViewModel.swift"
    text = path.read_text(encoding="utf-8")
    if "public private(set) var localImportRequest" not in text:
        text = text.replace(
            "    public var fileURL: URL?\n",
            "    public private(set) var localImportRequest: NewProfileView.LocalImportRequest?\n    public private(set) var isReading = false\n",
            1,
        )
        text = text.replace("            fileURL = localImportRequest.fileURL\n", "            self.localImportRequest = localImportRequest\n", 1)
        method = '''    public func selectFile(_ url: URL) async {
        guard !isReading, !isSaving else { return }
        isReading = true
        defer { isReading = false }
        localImportRequest = nil
        do {
            let request = try await NewProfileView.LocalImportRequest.read(url)
            localImportRequest = request
            if profileName.isEmpty { profileName = request.name }
        } catch {
            alert = AlertState(action: "read imported profile file", error: error)
        }
    }

'''
        marker = "    public func resetFields() {\n"
        if marker not in text:
            raise SystemExit(f"resetFields marker not found: {path}")
        text = text.replace(marker, method + marker, 1)
        text = text.replace("        fileURL = nil\n", "        localImportRequest = nil\n", 1)
        text = text.replace("        let fileURL = await fileURL\n", "        let selectedContent = await localImportRequest?.content\n", 1)
        old = '''                    guard let fileURL else {
                        throw NSError(domain: "NewProfileViewModel", code: 0, userInfo: [NSLocalizedDescriptionKey: String(localized: "Missing file")])
                    }
                    configContent = try fileURL.withRequiredSecurityScopedAccess(
                        or: NSError(domain: "NewProfileViewModel", code: 0, userInfo: [NSLocalizedDescriptionKey: String(localized: "Missing access to selected file")])
                    ) {
                        try String(contentsOf: fileURL)
                    }
'''
        new = '''                    guard let selectedContent else {
                        throw NSError(domain: "NewProfileViewModel", code: 0, userInfo: [NSLocalizedDescriptionKey: String(localized: "Missing file")])
                    }
                    configContent = selectedContent
'''
        if old not in text:
            raise SystemExit(f"local config context not found: {path}")
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")


def patch_new_profile_menu(root: Path) -> None:
    path = root / "ApplicationLibrary/Views/Profile/NewProfileMenuView.swift"
    text = path.read_text(encoding="utf-8")
    if "@State private var readingFile" not in text:
        text = text.replace("        @State private var showQRScanner = false\n", "        @State private var showQRScanner = false\n        @State private var readingFile = false\n", 1)
        text = text.replace(
            "    #endif\n    #if os(macOS)\n",
            "    #endif\n    #if os(iOS)\n        @Environment(\\.scenePhase) private var scenePhase\n        @State private var documents: [URL] = []\n    #endif\n    #if os(macOS)\n",
            1,
        )
        old_types = '''        private static var importContentTypes: [UTType] {
            ["bpf", "json"].flatMap { UTType.types(tag: $0, tagClass: .filenameExtension, conformingTo: nil) }
        }
'''
        new_types = '''        private static var importContentTypes: [UTType] {
            #if os(iOS)
                [.data]
            #else
                ["bpf", "json", "jsonc"].flatMap { UTType.types(tag: $0, tagClass: .filenameExtension, conformingTo: nil) }
            #endif
        }
'''
        if old_types not in text:
            raise SystemExit(f"import content type context not found: {path}")
        text = text.replace(old_types, new_types, 1)
        refresh = '''    #if os(iOS)
        private func refreshDocuments() async {
            do {
                documents = try await BlockingIO.run {
                    let manager = FileManager.default
                    let folder = try manager.url(for: .documentDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
                    return try manager.contentsOfDirectory(
                        at: folder, includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey], options: .skipsHiddenFiles
                    ).filter { url in
                        guard url.isJSONProfile || url.pathExtension.lowercased() == "bpf",
                              let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
                        else { return false }
                        return values.isRegularFile == true && values.isSymbolicLink != true
                    }.sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
                }
            } catch {
                documents = []
                alert = AlertState(action: "read imported profile file", error: error)
            }
        }
    #endif

'''
        marker = "    private var menuContent: some View {\n"
        if marker not in text:
            raise SystemExit(f"menuContent marker not found: {path}")
        text = text.replace(marker, refresh + marker, 1)
        old_end = '''            }
        }
    }

    #if !os(tvOS)
        private func handleFileImport'''
        new_end = '''            }
            #if os(iOS)
                Section {
                    ForEach(documents, id: \\.self) { url in
                        FormButton {
                            handleFileImport(.success([url]))
                        } label: {
                            Label { Text(verbatim: url.lastPathComponent) } icon: { Image(systemName: "doc.text") }
                        }
                    }
                } header: {
                    Text("On My iPhone / sing-box")
                } footer: {
                    Text("Save a .json, .jsonc or .bpf file in this folder, then tap its name here.")
                }
            #endif
        }
        #if os(iOS)
        .task(id: scenePhase) {
            if scenePhase == .active { await refreshDocuments() }
        }
        .disabled(readingFile)
        .overlay { if readingFile { ProgressView() } }
        #endif
    }

    #if !os(tvOS)
        private func handleFileImport'''
        if old_end not in text:
            raise SystemExit(f"menuContent end context not found: {path}")
        text = text.replace(old_end, new_end, 1)
        start = text.index("        private func handleFileImport")
        end = text.index("    #endif\n\n    #if !os(tvOS)\n        private func handleQRScanResult", start)
        function = '''        private func handleFileImport(_ result: Result<[URL], Error>) {
            Task { @MainActor in
                do {
                    let urls = try result.get()
                    guard let url = urls.first, !readingFile else { return }
                    readingFile = true
                    defer { readingFile = false }

                    if url.isJSONProfile {
                        localImportRequest = try await NewProfileView.LocalImportRequest.read(url)
                        return
                    }

                    let data = try await BlockingIO.run { try url.readProfileData() }
                    let content = try LibboxProfileContent.from(data)
                    alert = AlertState(
                        title: String(localized: "Import Profile"),
                        message: String(localized: "Are you sure to import profile \\(content.name)?"),
                        primaryButton: .default(String(localized: "Import")) {
                            Task {
                                do {
                                    try await content.importProfile()
                                    environments.profileUpdate.send()
                                    complete()
                                } catch {
                                    alert = AlertState(action: "import profile", error: error)
                                }
                            }
                        },
                        secondaryButton: .cancel()
                    )
                } catch {
                    alert = AlertState(action: "read imported profile file", error: error)
                }
            }
        }
'''
        text = text[:start] + function + text[end:]
    path.write_text(text, encoding="utf-8")


def patch_main_view(root: Path) -> None:
    path = root / "SFI/MainView.swift"
    text = path.read_text(encoding="utf-8")
    if "@State private var localImport" not in text:
        text = text.replace(
            "    @State private var importProfile: LibboxProfileContent?\n",
            "    @State private var importProfile: LibboxProfileContent?\n    @State private var localImport: NewProfileView.LocalImportRequest?\n",
            1,
        )
        sheet = '''            .sheet(isPresented: $showConnections) {
                ConnectionsSheetContent()
            }
'''
        sheet_new = sheet + '''            .sheet(item: $localImport) { request in
                NavigationSheet(title: String(localized: "Import Profile")) {
                    NewProfileView(localImportRequest: request, onSuccess: { profile in
                        await SharedPreferences.selectedProfileID.set(profile.mustID)
                        selection = .dashboard
                    })
                    .environmentModel(environments)
                }
                .environment(\\.tabBottomInset, 0)
            }
'''
        if sheet not in text:
            raise SystemExit(f"connections sheet context not found: {path}")
        text = text.replace(sheet, sheet_new, 1)
        old = '''        } else if url.pathExtension == "bpf" {
'''
        new = '''        } else if url.isJSONProfile {
            Task { @MainActor in
                do {
                    localImport = try await NewProfileView.LocalImportRequest.read(url)
                } catch {
                    alert = AlertState(action: "read imported profile file", error: error)
                }
            }
        } else if url.isFileURL, url.pathExtension.lowercased() == "bpf" {
'''
        if old not in text:
            raise SystemExit(f"openURL context not found: {path}")
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")


def patch_info_plist(root: Path) -> None:
    path = root / "SFI/Info.plist"
    info = plistlib.loads(path.read_bytes())
    types = info.setdefault("CFBundleDocumentTypes", [])
    if not any("public.json" in item.get("LSItemContentTypes", []) for item in types if isinstance(item, dict)):
        types.append({
            "CFBundleTypeName": "sing-box JSON Configuration",
            "CFBundleTypeRole": "Viewer",
            "LSHandlerRank": "Alternate",
            "LSItemContentTypes": ["public.json", "$(BASE_PACKAGE_IDENTIFIER).jsonc"],
        })
    imported = info.setdefault("UTImportedTypeDeclarations", [])
    if not any(item.get("UTTypeIdentifier") == "$(BASE_PACKAGE_IDENTIFIER).jsonc" for item in imported if isinstance(item, dict)):
        imported.insert(0, {
            "UTTypeIdentifier": "$(BASE_PACKAGE_IDENTIFIER).jsonc",
            "UTTypeDescription": "JSON with Comments",
            "UTTypeConformsTo": ["public.text"],
            "UTTypeTagSpecification": {"public.filename-extension": ["jsonc"]},
        })
    path.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    root = parser.parse_args().source
    marker = root / "Library/Shared/URL+SecurityScopedAccess.swift"
    if "var isJSONProfile" in marker.read_text(encoding="utf-8"):
        print("ImportFix already present")
        return
    patch_url_helpers(root)
    patch_new_profile_view(root)
    patch_new_profile_model(root)
    patch_new_profile_menu(root)
    patch_main_view(root)
    patch_info_plist(root)
    print(f"applied ImportFix to {root}")


if __name__ == "__main__":
    main()
