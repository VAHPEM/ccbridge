# -*- coding: utf-8 -*-
"""The recording's own process (started by `eyes.Eyes`, in the private session): it reads the streams of the compositor's screen cast
and writes each frame to stdout. GStreamer may wait for ever: a `pipewiresrc` that is stopped while its thread still starts never ends,
and blocks every later one of its process (PipeWire 1.6.2). So nothing is stopped here: the process is killed, which always works.

    recorder.py NODE,NODE,...            # PipeWire's node of each part
stdout: for each frame `HEAD`, then its pixels (BGRx). The end of stdin ends the process."""
import os
import struct
import sys
import threading
import time

HEAD = struct.Struct("!IdIIII")                         # part, time (monotonic s), width, height, bytes a row, bytes of pixels


def main(nodes):
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    out, lock = os.fdopen(os.dup(1), "wb"), threading.Lock()
    os.dup2(2, 1)                                       # what a library prints does not get between the frames

    def came(sink, part):
        t = time.monotonic()
        sample = sink.emit("pull-sample")
        caps, buf = sample.get_caps().get_structure(0), sample.get_buffer()
        width, height = caps.get_value("width"), caps.get_value("height")
        data = buf.extract_dup(0, buf.get_size())
        if len(data) >= width * height * 4:             # an empty buffer only says that something else changed
            try:
                with lock:
                    out.write(HEAD.pack(part, t, width, height, len(data) // height, len(data)))
                    out.write(data)
                    out.flush()
            except OSError:
                os._exit(0)                             # nobody reads any more
        return Gst.FlowReturn.OK

    pipes = []
    for part, node in enumerate(nodes):
        pipe = Gst.parse_launch("pipewiresrc path=%s ! video/x-raw,format=BGRx ! "
                                "appsink name=sink sync=false max-buffers=0 emit-signals=true" % node)
        pipe.get_by_name("sink").connect("new-sample", came, part)
        pipe.set_state(Gst.State.PLAYING)
        pipes.append(pipe)
    while os.read(0, 1):
        pass
    os._exit(0)                                         # without GStreamer's own end, which may hang


if __name__ == "__main__":
    main(sys.argv[1].split(","))
