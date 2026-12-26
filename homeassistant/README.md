# bob_voice (Home Assistant)

Conversation agent for the room speaker (Voice PE). HA does microphone, speech-to-text and speaker; this
component posts the words to omi-ingest `POST /v1/voice/text-turn` and returns Bob's line (`src/omi_pipeline/room.py`).

- Timer sentences ("set a timer for 5 minutes") go to HA's own timer intents, because the timer rings on the speaker.
  Nothing else runs in HA; a timer that carries a command ("open the garage in 5 minutes") goes to Bob and his approval gate.
- Several speakers: the satellite that heard it is sent along, and omi-ingest gives each one its own device name
  (`OMI_ROOM_SPEAKERS`). The speaker id in the settings only counts when there is no satellite.
- Empty answer: HA stays quiet. omi-ingest unreachable: "I can't reach Bob right now."

Install: copy `custom_components/bob_voice` to `/config/custom_components/`, restart HA, add the integration
"Bob voice" (address, omi-ingest token, speaker id `voice-pe`). HA keeps the token in its config entry store.
This repo is the source; don't edit the copy on the HA volume.

Test (bare in-process HA core, no server, no devices), from this folder, in a Python 3.14 venv with
`homeassistant==<live version> pytest pytest-asyncio` and the pinned requirements of HA's `conversation` and
`assist_pipeline` manifests:

    python -c "import homeassistant, sys, pytest; sys.exit(pytest.main(['-q']))"

## Listening (1.2.0)

`listening.py` changes two of Home Assistant's own classes at start, for every speaker: the speech detector is warmed up, and listening ends after 8 s
without speech. Without it a short question right after the wake word is missed and the speaker listens for 15 s. If Home Assistant looks different after an
update, nothing is changed and the log says "Listening is left as it is". Needs a Home Assistant restart. Undo: put 1.1.0 back and restart; reloading is not enough.

## Hearing him out (1.3.0)

`hear_out.py`: a pause in the middle of a sentence ("Could you pull up the...") no longer ends the listening. The sound so far is transcribed with the microphone still
open; a whole sentence is answered at once, half a one is listened to further and transcribed again as one piece. It ends after 3 s of silence, at "never mind" or "stop",
or after 30 s. Only for speakers whose agent is Bob. If omi-ingest knows `POST /v1/voice/hearing`, it is told that he goes on, so the phone stays quiet; an older one is fine too.
If Home Assistant looks different, nothing is changed and the log says "A pause ends the listening, as Home Assistant does it". Undo: put 1.2.0 back and restart.

## A second wake word during an answer (1.3.1)

`second_wake.py`: "Hey Bob" while the first question is still being worked on. Home Assistant's Wyoming satellite then threw away everything the new turn heard, and
"listened" until the next wake word (PineVoice, 2026-12-25 21:10). If the code looks different after an update, nothing is changed and the log says
"A second wake word during an answer may be lost".

Before every Home Assistant update (and ask one short question on the PineVoice after it): `check_listening.py <new version>`.
