import SwiftUI

struct ContentView: View {
    @EnvironmentObject var rx: Receiver
    @State private var askAddress = false
    @State private var address = ""
    @FocusState private var nameFocused: Bool

    private let green = Color(red: 0.12, green: 0.48, blue: 0.30)
    private let greenEdge = Color(red: 0.18, green: 0.71, blue: 0.45)

    var body: some View {
        ZStack {
            Color(white: 0.07).ignoresSafeArea()
                .onTapGesture { nameFocused = false }
            VStack(spacing: 22) {
                header
                if rx.mixes.count > 1 { mixPicker }
                Spacer(minLength: 0)
                listenButton
                meter
                HStack(spacing: 12) {
                    Image(systemName: "speaker.fill").foregroundStyle(.secondary)
                    Slider(value: $rx.volume, in: 0...2)
                    Image(systemName: "speaker.wave.3.fill").foregroundStyle(.secondary)
                }
                .frame(maxWidth: 300)
                TextField("Your name (e.g. Vocals 2)", text: $rx.name)
                    .multilineTextAlignment(.center)
                    .padding(.vertical, 12)
                    .background(Color(white: 0.11), in: RoundedRectangle(cornerRadius: 10))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color(white: 0.2)))
                    .frame(maxWidth: 300)
                    .focused($nameFocused)
                    .submitLabel(.done)
                VStack(spacing: 4) {
                    Text(rx.status).font(.callout)
                    Text(rx.detail).font(.footnote).foregroundStyle(.secondary)
                }
                .multilineTextAlignment(.center)
                .frame(minHeight: 70, alignment: .top)
                Spacer(minLength: 0)
            }
            .padding(24)
        }
        .preferredColorScheme(.dark)
        .alert("Mac's address", isPresented: $askAddress) {
            TextField("e.g. 192.168.0.10", text: $address)
            Button("Connect") { rx.connect(manual: address) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Shown under the QR code in Intercom on the Mac.")
        }
    }

    private var header: some View {
        HStack {
            Text("INTERCOM").font(.headline).tracking(1).foregroundStyle(.secondary)
            Spacer()
            Menu {
                ForEach(rx.servers) { s in
                    Button { rx.connect(s) } label: {
                        if s.id == rx.server?.id { Label(s.name, systemImage: "checkmark") } else { Text(s.name) }
                    }
                }
                Divider()
                Button("Enter address…") { address = ""; askAddress = true }
            } label: {
                Label(rx.server?.name ?? "Find Mac", systemImage: "desktopcomputer")
                    .font(.subheadline)
                    .lineLimit(1)
            }
        }
    }

    private var mixPicker: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 8)], spacing: 8) {
            ForEach(rx.mixes) { m in
                let sel = m.id == rx.mixId
                Button { rx.pick(m) } label: {
                    Text(m.name)
                        .font(.body.weight(.semibold))
                        .lineLimit(1)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .foregroundStyle(sel ? .white : Color(white: 0.75))
                        .background(sel ? green : Color(white: 0.11), in: Capsule())
                        .overlay(Capsule().stroke(sel ? greenEdge : Color(white: 0.2)))
                }
                .buttonStyle(.plain)
            }
        }
    }

    private var listenButton: some View {
        let mixName = rx.mixes.count > 1 ? rx.mixes.first(where: { $0.id == rx.mixId })?.name : nil
        return Button { rx.toggleListen() } label: {
            VStack(spacing: 6) {
                Text(rx.listening ? "Listening" : "Tap to\nlisten")
                    .font(.system(size: 26, weight: .bold))
                    .multilineTextAlignment(.center)
                if let mixName { Text(mixName).font(.subheadline).opacity(0.85) }
            }
            .foregroundStyle(.white)
            .frame(width: 220, height: 220)
            .background(Circle().fill(rx.listening ? green : Color(white: 0.16)))
            .overlay(Circle().inset(by: 3).stroke(rx.listening ? greenEdge : Color(white: 0.13), lineWidth: 6))
        }
        .buttonStyle(.plain)
        .disabled(!rx.connected && !rx.listening)
        .opacity(rx.connected || rx.listening ? 1 : 0.5)
    }

    private var meter: some View {
        let db = rx.level > 0 ? 20 * log10(rx.level) : -60
        let fill = CGFloat(max(0, min(1, (db + 60) / 60)))
        return GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(Color(white: 0.13))
                Capsule().fill(greenEdge).frame(width: g.size.width * fill)
                    .animation(.linear(duration: 0.15), value: fill)
            }
        }
        .frame(width: 260, height: 10)
    }
}
