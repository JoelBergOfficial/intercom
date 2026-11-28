import SwiftUI

@main
struct IntercomApp: App {
    @StateObject private var rx = Receiver()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(rx)
                .onAppear { rx.begin() }
                #if os(macOS)
                .frame(minWidth: 360, minHeight: 640)
                #endif
        }
        #if os(macOS)
        .windowResizability(.contentMinSize)
        #endif
    }
}
