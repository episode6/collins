# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
"""The kit's client end of a reach stream, and the programs its probe runs."""

import hashlib
import json
import sys
import threading
import unittest
from unittest import mock

from conformance import fake_claude
from conformance.kit import client as apiclient
from conformance.kit import probe, proto, reach, shapes, ws

P = proto.load()


class FakeConnection:
    channel = "reach"
    name = "reach"

    def __init__(self):
        self.sent = []
        self.frames = []

    def send(self, message):
        self.sent.append(message)

    def send_binary(self, data):
        self.frames.append(P.unpack_frame(data))


class ReachEndTests(unittest.TestCase):
    def setUp(self):
        self.client = apiclient.Client("/nowhere")
        self.end = reach.ReachEnd(self.client)
        self.wire = self.client.reach = FakeConnection()

    def event(self, **message):
        self.client._event(self.wire, message, 0.0)

    def frame(self, stream, offset, data=b"", flags=0):
        self.client._binary(self.wire, P.pack_frame(P.TAG_REACH, flags, stream, offset, data), 0.0)

    def open(self, stream=1):
        self.event(t="reach.open", stream=stream, pty=2, kind="exec", argv=["a"])
        return self.end.streams[-1]

    def test_frames_in_order_are_kept_and_credited(self):
        stream = self.open()
        self.frame(1, 0, b"one")
        self.frame(1, 3, b"two", P.FLAG_REACH_EOF)
        self.assertEqual((bytes(stream.received), stream.eof), (b"onetwo", True))
        self.assertEqual([m["bytes"] for m in self.wire.sent], [3, 3])
        self.assertEqual((self.end.faults, self.client.violations), ([], []))

    def test_what_breaks_the_framing_is_a_fault(self):
        for frames in (
            [(1, 5, b"x", 0)],  # an offset that is not the count before it
            [(1, 0, b"x", P.FLAG_REACH_EOF), (1, 1, b"y", 0)],  # after the last frame
            [(9, 0, b"x", 0)],  # a stream nobody opened
            [(1, 0, b"x" * (P.REACH_FRAME_MAX + 1), 0)],
        ):
            self.setUp()
            self.open()
            for stream, offset, data, flags in frames:
                self.frame(stream, offset, data, flags)
            self.assertEqual(len(self.end.faults), 1, frames[0][:2])

    def test_a_frame_past_the_window_is_a_fault(self):
        stream = self.open()
        stream.hold = True
        for index in range(P.REACH_WINDOW // P.REACH_FRAME_MAX):
            self.frame(1, index * P.REACH_FRAME_MAX, b"x" * P.REACH_FRAME_MAX)
        self.assertEqual(self.end.faults, [])
        self.frame(1, P.REACH_WINDOW, b"x")
        self.assertEqual(len(self.end.faults), 1)

    def test_credit_for_bytes_never_sent_is_a_fault(self):
        stream = self.open()
        self.end.frame(stream, b"four")
        self.event(t="reach.credit", stream=1, bytes=4)
        self.assertEqual((stream.outstanding, self.end.faults), (0, []))
        self.event(t="reach.credit", stream=1, bytes=1)
        self.assertEqual(len(self.end.faults), 1)

    def test_what_belongs_on_another_connection_is_a_violation(self):
        self.event(t="reach", pty=1)
        self.assertEqual(len(self.client.violations), 1)
        self.client._event(self.client.primary, {"t": "reach.close", "stream": 1}, 0.0)
        self.assertEqual(len(self.client.violations), 2)
        frame = P.pack_frame(P.TAG_REACH, 0, 1, 0, b"x")
        self.client._binary(self.client.primary, frame, 0.0)
        self.assertEqual(len(self.client.violations), 3)


class ProgramTests(unittest.TestCase):
    """`fake_claude.Child`'s reports, read back as `probe.Program` reads them."""

    def run_child(self, spec, act=lambda child: None):
        reports = []
        over = threading.Event()

        def report(text):
            reports.append(text)
            if " end " in text:
                over.set()

        with mock.patch.object(fake_claude, "report", report):
            child = fake_claude.Child("1", json.loads(json.dumps(spec)))
            act(child)
            self.assertTrue(over.wait(20))
        owner = mock.Mock()
        owner.take = lambda prefix: [r for r in reports if r.startswith(prefix)]
        program = probe.Program(owner, "1")
        program._read()
        return program

    def python(self, code, **spec):
        return {"argv": [sys.executable, "-c", code], **spec}

    def test_both_outputs_and_the_status(self):
        code = "import sys; sys.stdout.write(sys.stdin.read()); sys.stderr.write('e'); sys.exit(7)"

        def act(child):
            child.type(b"typed")
            child.end_input()

        program = self.run_child(self.python(code), act)
        self.assertEqual((bytes(program.stdout), bytes(program.stderr), program.status), (b"typed", b"e", 7))

    def test_a_fed_program_and_the_digest_of_its_output(self):
        code = "import sys, shutil; shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)"
        program = self.run_child(self.python(code, feed=300_001, digest=True))
        data = probe.pattern(300_001)
        self.assertEqual(program.digests["out"], (len(data), hashlib.sha256(data).hexdigest()))
        program.check_digest("out", data)

    def test_a_killed_program_and_a_missing_one(self):
        program = self.run_child(self.python("input()"), lambda child: child.kill())
        self.assertEqual(program.status, 137)
        program = self.run_child({"argv": ["kit-no-such-program"]})
        self.assertEqual(program.status, 127)

    def test_fill_adds_arguments(self):
        program = self.run_child(
            self.python("import sys; print(len(sys.argv), len(sys.argv[2]))", fill=[3, 50])
        )
        self.assertEqual(bytes(program.stdout), b"4 50\n")


class WireTests(unittest.TestCase):
    def test_an_abort_while_a_frame_is_being_sent_is_a_closed_connection(self):
        """The reader answers a ping or a close as the kit's own thread
        aborts: `Closed`, which the reader expects, not an AttributeError."""
        import socket

        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        socket_ = ws.WebSocket("/nowhere")
        socket_._sock = ours

        class Lock:
            def __enter__(self):
                socket_.abort()

            def __exit__(self, *_):
                return False

        socket_._send_lock = Lock()
        with self.assertRaises(ws.Closed):
            socket_.send_binary(b"late")

    def test_the_events_either_peer_sends_are_a_servers_too(self):
        names = shapes.event_types_from_service()
        self.assertIn("reach.open", names)
        self.assertIn("reach.close", names)
        self.assertNotIn("reach.result", names)


if __name__ == "__main__":
    unittest.main()
