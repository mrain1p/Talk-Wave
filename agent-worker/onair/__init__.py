"""Putting Talk Wave audio on the station's air — the machinery both
pathways share.

Two features air a caller's actual voice: the voicemail studio (one reviewed
clip, uploaded as a voice drop over the station's admin API since SUB/WAVE
1.36 — voicemail/air.py) and the live call relay (a stream of turn clips,
pushed by the worker while the call runs). The relay's transport lives here
— the mixer's telnet door, the tokened clip URL the mixer fetches, the chunk
store — and the studio shared it until the drop gave one reviewed clip a
first-class door (the subwave#1424 ask).
"""
