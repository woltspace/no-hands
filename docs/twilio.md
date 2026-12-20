# Phone-number line (Twilio)

Call the Wolts from the normal Phone app. Twilio carries the call. The bridge on the Mac handles it exactly like a Linphone call: same transcription, same Wolt sessions, same switch/music controls. Linphone over Tailscale remains the HD line. The two share one "busy" flag: one call at a time.

## How a call goes

1. You dial the Twilio number. Twilio POSTs `https://<public_host>/twilio/voice?step=start` (Cloudflare tunnel → Mac loopback `127.0.0.1:18977`).
2. The bridge checks Twilio's request signature and the account, then:
   - caller ID not on the allowlist → `<Reject/>`, nothing else happens;
   - after 5 calls with two wrong PINs each within an hour, every call is rejected for an hour;
   - line busy → "La ligne est occupée", hang up.
3. "Code." → 6 digits, 2 tries. The PIN is stored only as a PBKDF2 hash.
4. Menu: "1 pour Milo, 2 pour Jules". Only routes the bridge knows right now are listed. The menu link carries proof that this call passed the PIN.
5. `<Connect><Stream>` to `wss://<public_host>/twilio/stream` with a one-time token (bound to the call and the line, valid 2 min, single use).
6. The bridge checks the WebSocket's signature, then the token, then runs the call. Twilio's 8 kHz mu-law is converted to and from the bridge's 48 kHz.

The tunnel has no Cloudflare Access on `phone.example.com`: Twilio cannot log in. Every request must instead be signed with the account's Auth Token, which is the security boundary. The bridge itself listens only on loopback.

## One-time setup (owner, on the Mac)

In the Twilio console:
1. Create the account and upgrade it. Turn **auto-recharge off**, load a small balance, and set a usage alert.
2. Buy one Canadian local number. Complete the address/regulatory step if asked.
3. Voice → Settings → Geo permissions: leave every country **off** (this line is inbound only).

In the Mac Terminal:
```sh
cd ~/.woltspace/wolts/apps/no-hands
.venv/bin/python setup.py twilio-config --name personal
```
It asks for:
- the Account SID and Auth Token (hidden);
- the Twilio number;
- your cell number(s);
- a 6-digit PIN (hidden, typed twice);
- the public host (default `phone.example.com`).

It writes `runtime/personal/twilio.json` (mode 600) and offers to point the number's voice webhook at the line. Then: **Stop phone, Start phone** in the app. The service log should show `Twilio line listening on loopback port 18977`.

Other commands:
- `setup.py twilio-pin --name personal`: change the PIN.
- `setup.py twilio-point --name personal`: re-point the number.
- `setup.py twilio-callerid +1XXXXXXXXXX --name personal`: errand calls show that number (it must first be a Verified Caller ID in Twilio: Phone Numbers > Manage > Verified Caller IDs). `off` goes back to the Twilio number. Callbacks then ring that number, not the line.

Restart the phone after either.

The Cloudflare side (the keeper does this from the lodge): an ingress rule `phone.example.com → http://host.docker.internal:18977`, placed before the wildcard rule.

## Checks

- **Tests:**
  - `test_twilio_auth.py`: signature, matching Twilio's own validator when `twilio` is installed; PIN; tokens; lockout; mu-law; resampling.
  - `test_twilio_stream.py`: the full screening plus audio both ways on loopback.
  - `test_twilio_setup.py`.
- **First live calls:**
  - from another phone: rejected;
  - wrong PIN twice: hang up;
  - right PIN, 1: Milo; 2: Jules.
  - The call log (`logs/call-*.jsonl`) shows `ingress: twilio`, the CallSid and input levels.
- **Cost:** about 0.0125 USD/min inbound (number 1.15 USD/month). Check the Twilio console after the first calls.

## Outbound errand calls (standby, off by default)

A Wolt (Jules) prepares a **booking card**. The owner approves it. Then the keeper Wolt places it:

    python3 voice.py --profile <profile> outbound < card.json

    {"id":"resto-2026-12-05","to":"+15145550123","business":"Restaurant X","purpose":"réserver une table pour deux samedi soir",
     "language":"fr","details":{"nom":"Alex","date":"samedi 5 décembre","heure":"19 h 30","personnes":"2"},"max_minutes":10}

- **Card rules:**
  - only those fields;
  - single-line strings of at most 160 characters;
  - at most 8 details;
  - a +1 North American number (no 900/976/N11);
  - `fr` or `en`;
  - at most 10 minutes;
  - a unique id (`[a-z0-9-]`, 4–40).
- **Limits:** at most 5 calls a day. Each approved card is used once, and so is its stream token.
- **The call:**
  - The opening is fixed text: AI disclosure plus a transcription notice.
  - Every answer comes from a **tool-less caller**: `claude -p --tools "" --safe-mode` inside the lodge container (`docker exec`, `NOHANDS_CALLER_*` env to override). It sees only the card and the transcript: no Wolt memory, no files, no tools.
  - It never pays or accepts terms. When it is done it says goodbye, and the bridge hangs up.
- **Afterwards:** `runtime/<profile>/outbound/result-<id>.json` holds the transcript, and the keeper Wolt gets an alert to report to the owner.
- **Turning it on:**
  1. `setup.py twilio-outbound on --name personal`;
  2. turn Canada ON in Twilio > Voice > Geo permissions;
  3. restart the phone.
- **Same-user caveat:** the approval is procedural, since any same-user process can reach the control port. What holds no matter what: the tool-less caller, the card limits, the daily cap, Twilio's TimeLimit, Twilio's geo permissions, and the account's balance with no auto-recharge.

## Not in this version

Meeting mode: the keeper listens silently and acts only on « Milo, … », and the owner's spoken request is the approval.
