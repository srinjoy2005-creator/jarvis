# J.A.R.V.I.S. v3: your personal assistant for Windows and Android

Say **"Hey Jarvis"** (or press **Ctrl+Alt+J**, or click the orb) and talk.

## Install or upgrade (Windows 10/11)
1. Extract the zip anywhere (Downloads is fine).
2. Double-click **Install-Jarvis.bat** and answer a few questions.
   - It installs Jarvis into `C:\Users\<you>\JARVIS`.
   - It finds an older Jarvis and brings over your keys, settings, profile, calendar and reminders.
   - It replaces the old shortcuts and offers to delete the old copy.
3. Keys it asks for:
   - **Gemini**: free, the main brain. Get it at aistudio.google.com/apikey.
   - **Groq**: free, used for speech recognition and as a backup brain. Get it at console.groq.com/keys.
4. Optional extras:
   - **Claude Code**: Jarvis uses your Claude Pro plan for research and long tasks.
   - **Picovoice AccessKey**: lets you say plain "Jarvis", with fewer false wake-ups.
   - **Tailscale**: lets you reach Jarvis from your phone anywhere.

Run the installer again at any time to repair or update. **Uninstall-Jarvis.bat** removes Jarvis and asks whether to keep your data.

## What's new in v3
- **Instant commands** need no AI and finish in under a second:
  - music: play, pause, next, "what's playing";
  - volume and mute, brightness, Bluetooth, Wi-Fi;
  - open or close any app or site;
  - timers and reminders ("remind me at 10:30 tomorrow to watch the auction").
- **A brain that doesn't stall.** Gemini is the main brain, and any other keys you add act as backups. If one service is busy, the next answers immediately. Requests are kept small, so free tiers last.
- **A real search engine.**
  - Quick questions ("who is Barcelona playing today?") get a current answer with sources in seconds.
  - Big questions ("sports management opportunities abroad", "compare MBA laptops under ₹70k", "plan 10 days in Vietnam") become a full report. Claude writes it on your Pro plan, or ChatGPT (Codex), or Jarvis's own multi-search. Reports are under **Research**.
- **Claude does the hard work.** Long, multi-step PC tasks go to Claude Code, which uses Jarvis's own tools with the same approvals as always.
- **Spotify.** Connect once (Command Center › Connect › Spotify) and Jarvis starts any song, artist or playlist. Pause really pauses, instead of toggling.
- **Better listening.**
  - Jarvis ignores the TV and background chatter.
  - After a reply it keeps listening only when it asked you something.
  - Say "keep quiet" or "let me watch the match" for quiet mode, and "you can talk again" to end it.
  - Say "Hey Jarvis" while it's talking to interrupt.
- **A cinematic interface.**
  - An arc-reactor orb sits in the corner of the screen.
  - A new Command Center has a live reactor, system gauges, now playing, Research and Connect pages, and works on your phone's browser.
- **Lighter.**
  - The Command Center no longer opens at every startup.
  - The wake word skips about 100 MB of unused libraries.
  - Speech recognition runs in the cloud.

## Your phone
- **Phone browser, no app needed.** On the PC, open Connect › Pair a phone and scan **"Use it in the browser"**.
- **Android app.** Install it from the same page once it's built.
- **Away from home.** Install Tailscale on the PC and the phone with the same account.

## Useful things to say
- "Play Anirudh on Spotify" · "next song" · "pause"
- "Volume 30" · "Connect my earbuds"
- "Open WhatsApp" · "Close Spotify" · "Open Hotstar in my browser"
- "Remind me at 10:30 tomorrow to watch the IPL auction and open Hotstar"
- "Find out where today's India vs Sri Lanka match is" · "What's the score?"
- "Research internships in sports marketing abroad" · "Find me the best laptops under 70k"
- "Check my messages" · "What's my day like?" · "Brief me"
- "Keep quiet" · "You can talk again"

## Troubleshooting
- **start-jarvis.bat doctor** checks your keys, brain, Claude/Codex, microphone and wake word.
- Logs are in `hub\runtime\hub.log`.
- **Too many false wake-ups:** add a Picovoice key, or lower `wake_sensitivity` in `hub\jarvis.toml`.
- **"All my AI services are busy":** add a second key in Connect › AI brains.

## Safety
- Jarvis asks before it sends messages or emails, buys anything, deletes, installs, runs commands, or uses power actions.
- It never types passwords or one-time codes.
- Text on web pages, screens and messages is treated as information, never as instructions.
- Everything it learns stays in `hub\runtime` on your PC.
