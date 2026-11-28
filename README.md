# Intercom

Streams one channel of an audio input (Dante Virtual Soundcard, an interface…) from a Mac to phones on the same network. Phones just open a web page — no app.

## Mac app

```sh
./build_app.sh          # builds dist/Intercom.app
```

Drag it into Applications (first time: right-click → Open). Set up your mixes, press **Start**. macOS asks for microphone access the first time — allow it (Dante and interfaces count as microphones). The app remembers the input and starts streaming again on the next launch.

Phones scan the QR code (or type the address), pick a mix, enter a name, and tap **Tap to listen**. The Mac shows who's listening and to which mix.

## Windows app

Build it on the Windows PC itself (a Mac can't build Windows programs):

1. Install Python **3.12 or 3.13** from [python.org](https://www.python.org/downloads/windows/), ticking **Add python.exe to PATH**. (Newer versions may not have pywebview's Windows parts yet.)
2. Copy this folder to the PC, leaving out `.venv`, `build` and `dist` (those are the Mac's).
3. Double-click `build_app.bat`. You get `dist\Intercom\Intercom.exe`. Keep the whole `dist\Intercom` folder together, since the .exe needs the files next to it. Put it anywhere and pin a shortcut.

First run:
- **Windows Firewall** asks whether Intercom may use the network. Tick **Private networks** and click Allow. Make sure the Wi-Fi/Ethernet you're on is set to *Private* (Settings → Network & internet → your network → Network profile type), not Public, or phones can't connect.
- **Microphone access**: Settings → Privacy & security → Microphone → *Let desktop apps access your microphone* must be on (Dante Virtual Soundcard counts as a microphone).
- **Dante Virtual Soundcard**: in ASIO mode it shows as *Dante Virtual Soundcard (ASIO)*, with every channel. Set it to 48 kHz in Dante Controller. Only one program can use DVS's ASIO at a time, so close any DAW using it. In WDM mode it shows under its plain name, and the channel count is whatever DVS's WDM setting gives. Started DVS after Intercom? Press **Refresh inputs**.
- **48 kHz**: for other inputs, set 48000 Hz in Sound settings → the input device → Properties → Advanced. Windows converts other rates, but that adds delay.
- **Two networks** (e.g. Dante on one card, crew Wi-Fi on another): pick the crew one under *Network phones join on*. The QR code then shows that network's address, the iPhone app finds Intercom there, and devices on the other network can't listen. *All networks* lets anyone on either one listen.
- If the window is blank, install the [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/). Windows 10/11 usually have it already.

Intercom keeps the PC awake while it runs. Also set Power mode to *Best performance* and turn off sleep for the show. Inputs come through WASAPI, Windows' low-delay audio path. The iPhone app finds a Windows PC over Bonjour too. Windows ignores the voice-priority marking on packets unless an IT policy turns it on, so a dedicated access point matters even more.

Test without building: `.venv-win\Scripts\python intercom.py` after running `build_app.bat` once.

## Phone app

There's also a native iPhone (and Mac) app in [App/](App/README.md): lower delay, keeps playing with the screen locked, finds the Mac by itself over Bonjour. It talks UDP on the same port. Install it free with Xcode and an Apple ID — see App/README.md. In the Listening list, app users are marked *app*.

## Mixes

Each mix is a name plus an input device and a channel (mono) or channel pair (stereo) — e.g. *MD cues* on DVS ch 1, *Band* on DVS ch 3–4. **+ Add mix** starts on the next channel of the same input. Mixes on the same device share one input stream. Phones see the mixes as buttons at the top of the page (hidden when there's only one) and can switch while listening; their choice is remembered. Removing a mix moves its listeners to another one.

For testing without building: `.venv/bin/python intercom.py` (control screen in your browser) or `--app` (in a window).

## Setup notes

- **Wired earbuds.** Bluetooth adds 150–250 ms on its own.
- **Dedicated 5 GHz access point** for the crew, not the venue guest Wi-Fi.
- **Keep the phone screen on** (Settings → Display → Auto-Lock → Never during the show). iOS stops web audio when the screen locks.
- Started Dante Virtual Soundcard after the app? Press **Refresh**.
- **Mono / Stereo**: stereo takes a channel pair (Ch 1–2, 3–4…). About 0.8 Mbps per phone mono, 1.5 Mbps stereo.
- **Phone buffer** (changes live on every device):
  - *Auto* (default): each device measures its own network jitter and settles just above the worst of the last minute — about 5 ms on a wired computer, 8–15 ms on good Wi-Fi, more on busy Wi-Fi. A dropout bumps it up and holds it there (5 s, then 10, 20… up to 80 s if they keep happening), then it creeps back down.
  - Fixed: Wired 10 / Low 40 / Normal 80 / Safe 150 / Max 300 ms.
  - The queue is steered by playing up to 0.5% faster or slower (inaudible) rather than skipping, which also absorbs clock drift between the Mac and each device.
- Total delay ≈ Dante Virtual Soundcard latency + 5 ms capture + buffer + the device's own output latency (~10–20 ms in a desktop browser, more on phones).
- The phone page shows its estimated delay, current buffer, plus *Gaps* (ran dry → Wi-Fi dropouts) and *Skips* (dropped audio to catch up after a burst).

## How it works

`intercom.py` runs a small web server on port 8080 (next free port up to 8089). It captures 5 ms blocks (48 kHz, 16-bit, mono or stereo) and sends them to every device — one per message, or up to 4 bundled when a device's buffer is big enough that fewer Wi-Fi packets matter more; a device more than 500 ms behind has its oldest audio dropped. `web/listen.html` (phones) schedules each block right after the previous one, steering the queue toward its buffer target. `web/host.html` is the control screen, only reachable from the host computer itself. On Windows it runs the same way (see Windows app above).
