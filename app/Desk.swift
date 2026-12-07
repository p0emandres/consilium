// Consilium: a native window onto your Hermes agents — what they did, what they made, what waits on you,
// and the controls to answer, approve, hand over files and steer them.
// The display is the HUD page served by server/server.py (127.0.0.1:<port>/hud); this app is its native
// home: its own window and Dock icon, a Dock badge with the count waiting, notifications when an agent needs you,
// files dropped on the window go to an agent, PDFs open in native PDFKit windows, drafts open in Mail.
import AppKit
import PDFKit
import UserNotifications
import WebKit

let HOME = FileManager.default.homeDirectoryForCurrentUser.path
let ENV = ProcessInfo.processInfo.environment
/// The same config file the server reads (~/.consilium/config.json, or CONSILIUM_CONFIG).
let CONFIG: [String: Any] = {
    let path = ENV["CONSILIUM_CONFIG"] ?? HOME + "/.consilium/config.json"
    guard let d = FileManager.default.contents(atPath: (path as NSString).expandingTildeInPath),
          let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return [:] }
    return j
}()
let PORT = ENV["CONSILIUM_PORT"] ?? (CONFIG["port"] as? Int).map(String.init) ?? (CONFIG["port"] as? String) ?? "4791"
/// Where server.py is: CONSILIUM_SERVER, else the path build.sh wrote into the app (the repo it was built from).
let SERVER = ENV["CONSILIUM_SERVER"] ?? (Bundle.main.object(forInfoDictionaryKey: "ConsiliumServer") as? String) ?? ""
let HUD = URL(string: "http://127.0.0.1:\(PORT)/hud")!

func expand(_ p: String) -> String { (p as NSString).expandingTildeInPath }

/// A web view that also takes files dragged in from Finder and hands their paths to the page.
final class DropWeb: WKWebView {
    override init(frame: CGRect, configuration: WKWebViewConfiguration) {
        super.init(frame: frame, configuration: configuration)
        registerForDraggedTypes([.fileURL])
    }
    required init?(coder: NSCoder) { fatalError() }
    func files(_ s: NSDraggingInfo) -> [String] {
        (s.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []).map(\.path)
    }
    override func draggingEntered(_ s: NSDraggingInfo) -> NSDragOperation {
        if files(s).isEmpty { return super.draggingEntered(s) }
        evaluateJavaScript("window.deskDragging && deskDragging(true)"); return .copy
    }
    override func draggingUpdated(_ s: NSDraggingInfo) -> NSDragOperation { files(s).isEmpty ? super.draggingUpdated(s) : .copy }
    override func draggingExited(_ s: NSDraggingInfo?) { evaluateJavaScript("window.deskDragging && deskDragging(false)"); if let s { super.draggingExited(s) } }
    override func performDragOperation(_ s: NSDraggingInfo) -> Bool {
        let f = files(s)
        if f.isEmpty { return super.performDragOperation(s) }
        evaluateJavaScript("deskDragging(false)")
        if let j = try? JSONSerialization.data(withJSONObject: f), let js = String(data: j, encoding: .utf8) { evaluateJavaScript("window.deskDropped && deskDropped(\(js))") }
        return true
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate, UNUserNotificationCenterDelegate {
    var window: NSWindow!
    var web: DropWeb!
    var pdfWindows: [NSWindow] = []
    var tries = 0, startedServer = false

    func applicationDidFinishLaunching(_ n: Notification) {
        buildMenu()
        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "desk")
        cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")
        web = DropWeb(frame: .zero, configuration: cfg)
        web.navigationDelegate = self; web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")

        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1600, height: 1000)
        let size = NSSize(width: min(1640, screen.width - 40), height: min(1020, screen.height - 40))
        window = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Consilium"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = NSColor(red: 0.02, green: 0.027, blue: 0.04, alpha: 1)
        window.appearance = NSAppearance(named: .darkAqua)
        window.minSize = NSSize(width: 1100, height: 680)
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("ConsiliumMain")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
        load()
        snapshotIfAsked()
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool { window.makeKeyAndOrderFront(nil); return true }

    // ---------------------------------------------------------------- the page and its service
    func load() { web.load(URLRequest(url: HUD, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 6)) }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        if !startedServer { startedServer = true; startServer() }
        tries += 1
        if tries < 60 { DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { self.load() } }
    }
    func webView(_ w: WKWebView, didFinish n: WKNavigation!) { tries = 0 }
    func startServer() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"].first { FileManager.default.isExecutableFile(atPath: $0) }!)
        guard FileManager.default.fileExists(atPath: SERVER) else { NSLog("Consilium: server.py not found at \(SERVER); set CONSILIUM_SERVER or rebuild the app"); return }
        p.arguments = [SERVER]
        p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
        try? p.run()
    }
    // links to the wider world open in the browser or Mail; the page itself stays here
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let u = a.request.url, a.targetFrame?.isMainFrame == true, u.host != "127.0.0.1" || u.scheme == "mailto" {
            NSWorkspace.shared.open(u); return decisionHandler(.cancel)
        }
        decisionHandler(.allow)
    }
    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if let u = a.request.url { NSWorkspace.shared.open(u) }
        return nil
    }

    // ---------------------------------------------------------------- what the page asks the Mac to do
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        guard let b = m.body as? [String: Any], let cmd = b["cmd"] as? String else { return }
        let path = (b["path"] as? String).map(expand)
        switch cmd {
        case "reveal": if let path { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
        case "open": if let path { NSWorkspace.shared.open(URL(fileURLWithPath: path)) }
        case "mail": if let s = b["url"] as? String, let u = URL(string: s) { NSWorkspace.shared.open(u) }
        case "badge":
            let n = (b["n"] as? Int) ?? 0
            NSApp.dockTile.badgeLabel = n > 0 ? String(n) : nil
        case "notify":
            let ct = UNMutableNotificationContent()
            ct.title = (b["title"] as? String) ?? "An agent needs you"; ct.body = (b["body"] as? String) ?? ""; ct.sound = .default
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: ct, trigger: nil))
        case "pdf": if let path { openPDF(path, title: (b["title"] as? String) ?? (path as NSString).lastPathComponent) }
        default: break
        }
    }
    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse, withCompletionHandler h: @escaping () -> Void) {
        window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
        web.evaluateJavaScript("goto('home')"); h()
    }
    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification, withCompletionHandler h: @escaping (UNNotificationPresentationOptions) -> Void) {
        h(NSApp.isActive ? [] : [.banner, .sound])
    }

    func openPDF(_ path: String, title: String) {
        guard let doc = PDFDocument(url: URL(fileURLWithPath: path)) else { return }
        let v = PDFView(); v.document = doc; v.autoScales = true; v.displayMode = .singlePageContinuous
        v.backgroundColor = NSColor(red: 0.04, green: 0.055, blue: 0.075, alpha: 1)
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 980, height: 820), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        w.title = title; w.subtitle = (path as NSString).abbreviatingWithTildeInPath; w.appearance = NSAppearance(named: .darkAqua)
        w.contentView = v; w.isReleasedWhenClosed = false
        w.center(); w.makeKeyAndOrderFront(nil)
        pdfWindows.removeAll { !$0.isVisible }
        pdfWindows.append(w)
    }

    // ---------------------------------------------------------------- menu
    func buildMenu() {
        let main = NSMenu()
        let app = NSMenuItem(); let am = NSMenu()
        am.addItem(withTitle: "About Consilium", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        am.addItem(.separator())
        am.addItem(withTitle: "Hide Consilium", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        am.addItem(withTitle: "Quit Consilium", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        app.submenu = am; main.addItem(app)
        let edit = NSMenuItem(); let em = NSMenu(title: "Edit")
        for (t, s, k) in [("Undo", "undo:", "z"), ("Redo", "redo:", "Z"), ("Cut", "cut:", "x"), ("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")] {
            em.addItem(withTitle: t, action: Selector(s), keyEquivalent: k)
        }
        edit.submenu = em; main.addItem(edit)
        let view = NSMenuItem(); let vm = NSMenu(title: "View")
        let r = vm.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r"); r.target = self
        for i in 0..<9 {      // ⌘1 is the table; ⌘2…⌘9 are the agents, in the order the page lists them
            let it = vm.addItem(withTitle: i == 0 ? "The table" : "Agent \(i)", action: #selector(goSection(_:)), keyEquivalent: String(i + 1)); it.target = self; it.tag = i
        }
        let c = vm.addItem(withTitle: "Message an agent", action: #selector(comms), keyEquivalent: "m"); c.keyEquivalentModifierMask = [.command, .shift]; c.target = self
        vm.addItem(.separator())
        vm.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f").keyEquivalentModifierMask = [.command, .control]
        view.submenu = vm; main.addItem(view)
        let win = NSMenuItem(); let wm = NSMenu(title: "Window")
        wm.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        wm.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        win.submenu = wm; main.addItem(win)
        NSApp.mainMenu = main; NSApp.windowsMenu = wm
    }
    @objc func reload() { web.reload() }
    @objc func goSection(_ s: NSMenuItem) {
        web.evaluateJavaScript(s.tag == 0 ? "goto('home')" : "(id => id && goto(id))(agentIds()[\(s.tag - 1)])")
    }
    @objc func comms() { web.evaluateJavaScript("document.querySelector('#msgBtn').click()") }

    // ---------------------------------------------------------------- test hook: DESK_SNAPSHOT=out.png [DESK_JS='...'] draws the page and quits
    func snapshotIfAsked() {
        let env = ProcessInfo.processInfo.environment
        guard let out = env["DESK_SNAPSHOT"] else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) {
            self.web.evaluateJavaScript(env["DESK_JS"] ?? "0") { r, e in
                if let r { print("js:", r) }; if let e { print("js error:", e) }
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                    self.web.takeSnapshot(with: nil) { img, _ in
                        if let img, let t = img.tiffRepresentation, let rep = NSBitmapImageRep(data: t), let png = rep.representation(using: .png, properties: [:]) {
                            try? png.write(to: URL(fileURLWithPath: out))
                        }
                        exit(0)
                    }
                }
            }
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
