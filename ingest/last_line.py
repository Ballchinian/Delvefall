#a refusal ends with the reason. a crash names it under the traceback, and postgres adds a hint below that

import sys
import threading

LONGEST = 500


class LastLine:
    def __init__(self, stream):
        self.text = ""
        self._crash = None
        self._stream = stream
        self._thread = threading.Thread(target=self._pass_on, daemon=True)
        self._thread.start()

    def _pass_on(self):
        for raw in self._stream:
            sys.stdout.buffer.write(raw)
            sys.stdout.flush()
            #postgres cannot store a zero byte
            line = raw.decode("utf-8", "replace").replace("\x00", "").strip()
            if line and not self._is_below_the_error(raw, line):
                self.text = line.split("\r")[-1][:LONGEST]

    def _is_below_the_error(self, raw, line):
        if line == "Traceback (most recent call last):":
            self._crash = "frames"
        elif self._crash == "frames" and not raw.startswith(b" "):
            self._crash = "named"
        else:
            return self._crash == "named"
        return False

    def finish(self):
        self._thread.join(timeout=10)
