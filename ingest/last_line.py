#a refusal and a crash both end with the reason

import sys
import threading

LONGEST = 500


class LastLine:
    def __init__(self, stream):
        self.text = ""
        self._stream = stream
        self._thread = threading.Thread(target=self._pass_on, daemon=True)
        self._thread.start()

    def _pass_on(self):
        for raw in self._stream:
            sys.stdout.buffer.write(raw)
            sys.stdout.flush()
            #postgres cannot store a zero byte
            line = raw.decode("utf-8", "replace").replace("\x00", "").strip()
            if line:
                self.text = line.split("\r")[-1][:LONGEST]

    def finish(self):
        self._thread.join(timeout=10)
