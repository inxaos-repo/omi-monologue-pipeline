# Synthetic wake turn

"Hey Bob, pause my Spotify." spoken by piper (`en_US-ljspeech-medium`, trained on the public domain LJ Speech dataset), over faint generated noise. Nobody's voice was recorded.

Cut into six pieces with the lengths and the format of a phone turn (Opus, 48 kHz, mono). The first cut, at 1.38 s, goes through the word "pause". Whisper large-v3-turbo hears "Hey, Bob." and "was my Spotify." in the first two pieces, and "Hey, Bob, pause my Spotify." when they are joined. The four pieces of noise after them have an empty transcript, as noise has in the archive.
