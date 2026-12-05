# No Hands connector prototype

The local connector folder must be named `linphone` and contain this checkout. Its launcher uses the Lodge runtime library on PYTHONPATH and needs the bridge dependencies, ffmpeg, a configured private AudioSocket profile, and exactly one configured owner. The manifest maps the channel setting `profile` to VOICE_PROFILE. The connector runs the bridge itself and uses the existing bridge lock and listener. The supervised interpreter must have access to webrtcvad. A separate bridge process cannot own the same profile or listener concurrently.

Each authenticated call gets one conversation route. The Wolt uses the call control CLI to list available switch targets and pick an exact session. Every transcript and handoff greeting requires the Lodge to acknowledge the chosen session. A reply must match the call route, sending session and live turn identifier. The bridge announces the selected session at pickup and confirms a handoff after the target replies.

The draft targets the connector contract with sender_session. The inspected installed SDK lacks that capability. The isolated integration test uses the candidate SDK and real Unix broker with a fixture handler, synthetic AudioSocket frames and stubbed speech. A full Lodge trial with real session delivery, notify, speech services and a handset remains outstanding.
