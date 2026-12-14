"""Apply the small, revision-checked integration changes used by the Bugsy gateway."""

from pathlib import Path
import sys


def replace(path, old, new):
    source = path.read_text()
    if source.count(old) != 1:
        raise SystemExit(f"Unexpected AmphionLive source in {path}: {old!r}")
    path.write_text(source.replace(old, new))


def main(root):
    server = root / "amphionlive1/batched_server.py"
    engine = root / "amphionlive1/batched_engine.py"
    long_session = root / "amphionlive1/long_session.py"
    replace(server, "def main():\n    ap = argparse.ArgumentParser()",
            "def argument_parser():\n    ap = argparse.ArgumentParser()")
    replace(server, "    args = ap.parse_args()\n", "    return ap\n\n\ndef main():\n    ap = argument_parser()\n    args = ap.parse_args()\n")
    # Accept native-rate PCM and reply IDs through a private event path without changing upstream's wire API.
    replace(engine, "            if item[0] == 'audio' and audible and item[1] not in self.yielded_rids:",
            """            if getattr(self.engine, 'bugsy_events', False):
                rid = str(item[1])
                if item[0] == 'audio24' and audible and item[1] not in self.yielded_rids:
                    events.append({'type': 'audio', 'rid': rid, 'offset': item[2], 'pcm24k': item[3]})
                elif item[0] == 'end24' and audible and item[1] not in self.yielded_rids:
                    events.append({'type': 'audio.end', 'rid': rid, 'samples': item[2]})
                elif item[0] == 'cancel':
                    event = {'type': 'audio.cancel', 'rid': rid, 'reason': item[2]}
                    if len(item) > 3:
                        event.update(played_samples=item[3], played_text=item[4])
                    events.append(event)
                elif item[0] == 'metrics':
                    events.append({'type': 'tts.stats', 'rid': rid, **item[2]})
                elif item[0] == 'done' and item[2] == 'eos' and self.last_audio_rid == item[1]:
                    events.append({'type': 'audio.end', 'rid': rid})
            if item[0] == 'audio' and audible and item[1] not in self.yielded_rids:""")
    replace(engine, "                events.append({'type': 'audio', 'frame': item[2], 'pcm48k': item[3]})",
            """                event = {'type': 'audio', 'frame': item[2], 'pcm48k': item[3]}
                if getattr(self.engine, 'bugsy_events', False):
                    event['rid'] = str(item[1])
                    self.last_audio_rid = item[1]
                events.append(event)""")
    replace(engine, "            events.append(event)\n            self.yielded_rids.add(reply['rid'])",
            """            if getattr(self.engine, 'bugsy_events', False):
                event.update(rid=str(reply['rid']), detected_ms=time.monotonic() * 1000)
            events.append(event)
            self.yielded_rids.add(reply['rid'])""")
    replace(engine, "        return [{'type': 'reply.done', 'frame': self.f, 'reason': reason, 'text': mimo_decode(self.model, reply['ids'])}]",
            """        event = {'type': 'reply.done', 'frame': self.f, 'reason': reason, 'text': mimo_decode(self.model, reply['ids'])}
        if getattr(self.engine, 'bugsy_events', False):
            event.update(rid=str(reply['rid']), drains=reply['rid'] in self.draining)
        return [event]""")
    replace(engine, "events.append({'type': 'reply.started', 'frame': f})\n        if fires:",
            """events.append({'type': 'reply.started', 'frame': f})
            if getattr(self.engine, 'bugsy_events', False):
                events[-1]['rid'] = str(self.rid)
        if fires:""")
    replace(engine, "events.append({'type': 'reply.started', 'frame': f})\n            if token == self.im_end:",
            """events.append({'type': 'reply.started', 'frame': f})
            if getattr(self.engine, 'bugsy_events', False):
                events[-1]['rid'] = str(self.rid)
            if token == self.im_end:""")
    replace(engine, "                    s.observe_voice(pcm)\n                    s.encoder.push(pcm)",
            """                    previous = len(s.block_prob)
                    s.observe_voice(pcm)
                    if getattr(self, 'bugsy_events', False):
                        self._bugsy_voice(s, previous)
                    s.encoder.push(pcm)""")
    replace(engine, "    def _stamp_frames(self, s: BatchedSession) -> None:",
            """    def _bugsy_voice(self, s: BatchedSession, first: int) -> None:
        # Reuse the detector and its stricter floor while the assistant has a live reply.
        for block in range(first, len(s.block_prob)):
            stamp = time.monotonic() * 1000
            if s._speech(block, s.reply is not None):
                if not getattr(s, 'bugsy_voicing', False):
                    self._emit(s, [{'type': 'user.speech.started', 'server_ms': stamp}])
                s.bugsy_voicing, s.bugsy_quiet, s.bugsy_voiced_ms = True, 0, stamp
            elif getattr(s, 'bugsy_voicing', False):
                s.bugsy_quiet += 1
                if s.bugsy_quiet >= 3:
                    s.bugsy_voicing = False
                    self._emit(s, [{'type': 'user.speech.ended', 'server_ms': stamp,
                                    'last_voice_ms': s.bugsy_voiced_ms}])

    def _stamp_frames(self, s: BatchedSession) -> None:""")
    replace(long_session, "                self.reply_frame = None\n            elif kind == 'tool_call':",
            """                if e.get('rid') and self.log.entries and self.log.entries[-1]['kind'] == 'reply':
                    self.log.entries[-1]['rid'] = e['rid']
                self.reply_frame = None
            elif kind == 'audio.cancel' and e.get('rid'):
                # A reply already logged while draining may still have been interrupted in playback.
                for entry in reversed(self.log.entries):
                    if entry.get('rid') == e['rid']:
                        entry['cut'] = True
                        break
            elif kind == 'tool_call':""")
    replace(engine, "                    self.encoder_seconds.append(time.perf_counter() - te)",
            """                    ended = time.perf_counter()
                    self.encoder_seconds.append(ended - te)
                    if getattr(self, 'bugsy_events', False):
                        self.bugsy_encoder_span = {'encoder_start_ms': te * 1000, 'encoder_end_ms': ended * 1000}""")
    replace(engine, "        n_rows = len(self.rows)\n        t = time.perf_counter()",
            """        n_rows = len(self.rows)
        t = time.perf_counter()
        if getattr(self, 'bugsy_events', False):
            self.bugsy_thinker_start_ms = t * 1000""")
    replace(engine, "            s.emit([{'type': 'stats', 'frame': s.f, 'backlog_frames': s.backlog_frames,",
            """            extra = {}
            if getattr(self, 'bugsy_events', False):
                extra = {'context_used': self.thinker.pos[s.row], 'context_capacity': self.thinker.max_len}
            s.emit([{'type': 'stats', 'frame': s.f, 'backlog_frames': s.backlog_frames, **extra,""")

if __name__ == "__main__":
    main(Path(sys.argv[1]))
