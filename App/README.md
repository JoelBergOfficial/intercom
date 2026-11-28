# Intercom phone app

Native receiver for Intercom: lower delay than the web page, keeps playing with the screen locked, finds the Mac by itself. Builds for iPhone/iPad and Mac (the Mac version is handy for a wired machine in the media room).

## Put it on an iPhone (free Apple ID, no developer fee)

Once, on the Mac:
1. Open `Intercom.xcodeproj` in Xcode.
2. Xcode → Settings → Accounts → **+** → Apple ID, sign in (any Apple ID works).
3. Click the **Intercom** project → **Intercom** target → **Signing & Capabilities** → Team: pick *your name (Personal Team)*.
   If Xcode says the bundle identifier is taken, change `co.topsandtails.intercom` to something unique, e.g. `co.topsandtails.intercom.joel`.

For each phone:
1. Plug it into the Mac with a cable, unlock it, tap **Trust**.
2. On the phone: Settings → Privacy & Security → **Developer Mode** → on (it restarts).
3. In Xcode pick the phone at the top of the window, press **▶ Run**.
4. First time only, on the phone: Settings → General → **VPN & Device Management** → your Apple ID → **Trust**.
5. Open Intercom, allow **Local Network** when it asks.

**The free install expires after 7 days** — the app just won't open. Plug the phone in and press Run again (settings are kept). Do it the day before the show. Free accounts are also limited in how many devices/apps they can install to; if Xcode complains, that's why.

## Using it

- It finds the Mac automatically (top right shows which one). Not found? Tap it → *Enter address…* and type the address shown under the QR code on the Mac.
- Pick a mix, put your name in, tap **Tap to listen**. Lock the phone and put it in your pocket — it keeps playing.
- **Wired earbuds.** Bluetooth adds 150–250 ms.
- **Airplane mode, then Wi-Fi back on**, so the phone's other radios aren't competing.

The bottom of the screen shows the delay and: *Gaps* (ran out of audio), *Skips* (jumped ahead to catch up), *Lost* (a block that never arrived — silence for 5 ms) and *Saved* (a lost packet rebuilt from the copy in the next one).

## How it works

- **UDP**, same port as the web page (8080). The app says hello every second (mix, name, listening); the Mac replies with its config and, while listening, sends 5 ms blocks. Each packet also carries the previous block, so one lost packet costs nothing.
- Packets are marked as voice traffic (DSCP EF / `interactiveVoice`), which Wi-Fi routers put in their priority queue.
- **Jitter buffer** (`JitterBuffer.swift`) — same idea as the web page's Auto mode: measures how uneven arrivals are, keeps just enough queued, backs off after a dropout and creeps down again, steering by playing up to 0.5% faster/slower instead of skipping.
- **Output** (`AudioOutput.swift`) asks for a 128-frame (~2.7 ms) hardware buffer, playback audio session, background audio mode.
- **Discovery** — the Mac advertises `_intercom._udp` over Bonjour.

Testing on the Mac: build the macOS version and run
`Intercom.app/Contents/MacOS/Intercom -host 127.0.0.1 -listen YES -logStats YES` to print stats every 0.2 s.
