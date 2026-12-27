# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
"""The kit's client end of a reach stream, and the programs its probe runs."""

import errno
import hashlib
import json
import socket
import struct
import sys
import threading
import time
import types
import unittest
from unittest import mock

from conformance import __main__ as main
from conformance import fake_claude
from conformance.kit import client as apiclient
from conformance.kit import probe, proto, reach, shapes, ws
from conformance.kit.checks import reach as checks
from conformance.kit.reporter import CheckFailed, CheckSkipped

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

    def test_a_connection_is_asked_for_inside_the_offered_networks_alone(self):
        self.client.send_event = lambda *_args, **_fields: None
        self.end.settle = lambda: None

        def ask(host, pty=2):
            self.end.faults.clear()
            number = len(self.end.streams) + 1
            self.event(t="reach.open", stream=number, pty=pty, kind="tcp", host=host, port=80)
            return list(self.end.faults)

        self.end.offer(2, net=True, routes=["192.0.2.0/25", "192.0.2.1/24", 7, "192.0.2.200"])
        self.assertEqual(ask("192.0.2.10"), [])
        self.assertEqual((self.end.streams[-1].host, self.end.streams[-1].port), ("192.0.2.10", 80))
        for host, pty in (("192.0.2.200", 2), ("192.0.2.10", 3), ("a-name", 2), ("", 2)):
            self.assertEqual(len(ask(host, pty)), 1, (host, pty))
        no_pty = {"pty": "one", "net": True, "exec": True}
        for withdrawn in ({"net": False, "exec": True}, {"net": True}, no_pty):
            self.end.offer(2, net=True, routes=["192.0.2.0/25"])
            self.assertEqual(ask("192.0.2.10"), [])
            self.end.send_offer({"pty": 2, "routes": ["192.0.2.0/25"], **withdrawn})
            self.assertEqual(len(ask("192.0.2.10")), 1, withdrawn)

    def test_a_number_that_is_none_leaves_the_listener_alive(self):
        for number, port in enumerate(("http", True, None, [80]), 1):
            self.event(t="reach.open", stream=number, pty=2, kind="tcp", host="192.0.2.10", port=port)
            self.assertEqual((self.end.streams[-1].id, self.end.streams[-1].port), (number, 0))
        self.event(t="reach.credit", stream=1, bytes="many")
        self.assertEqual(self.end.streams[0].credited, 0)

    def test_an_open_that_crossed_a_new_offer_goes_by_either(self):
        self.client.send_event = lambda *_args, **_fields: None
        self.end.settle = lambda: None
        self.end.offer(2, net=True, routes=["192.0.2.0/24"])
        self.end.settle = lambda: self.event(
            t="reach.open", stream=1, pty=2, kind="tcp", host="192.0.2.10", port=80
        )
        self.end.offer(2, net=True, routes=["198.51.100.0/24"])
        self.assertEqual(self.end.faults, [])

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

    def test_the_digest_of_one_output_and_the_other_as_it_came(self):
        code = "import sys; sys.stdout.write('o' * 9000); sys.stderr.write('why')"
        program = self.run_child(self.python(code, digest="out"))
        program.check_digest("out", b"o" * 9000)
        self.assertEqual((bytes(program.stdout), bytes(program.stderr)), (b"", b"why"))
        self.assertNotIn("err", program.digests)

    def test_a_killed_program_and_a_missing_one(self):
        program = self.run_child(self.python("input()"), lambda child: child.kill())
        self.assertEqual(program.status, 137)
        program = self.run_child({"argv": ["kit-no-such-program"]})
        self.assertEqual(program.status, 127)

    def test_a_program_the_machine_will_not_start_says_so(self):
        """`E2BIG` is the machine's limit and no server's answer."""
        with mock.patch.object(fake_claude.subprocess, "Popen", side_effect=OSError(errno.E2BIG, "too long")):
            program = self.run_child(self.python("pass"))
        self.assertEqual((program.status, program.no_start), (127, "E2BIG"))
        self.assertGreater(program.arg_max, 0)

    def test_fill_adds_arguments(self):
        program = self.run_child(
            self.python("import sys; print(len(sys.argv), len(sys.argv[2]))", fill=[3, 50])
        )
        self.assertEqual(bytes(program.stdout), b"4 50\n")


class ConnectionTests(unittest.TestCase):
    """`fake_claude.Dialled`'s reports, read back as `probe.Connection` reads them."""

    def setUp(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(20)
        self.addCleanup(self.listener.close)
        self.reports = []
        self.moved = threading.Condition()
        patched = mock.patch.object(fake_claude, "report", self.report)
        patched.start()
        self.addCleanup(patched.stop)
        owner = mock.Mock()
        owner.take = self.take
        self.connection = probe.Connection(owner, "1")
        self.dialled = None

    def report(self, text):
        with self.moved:
            self.reports.append(text)
            self.moved.notify_all()

    def take(self, prefix):
        with self.moved:
            taken, self.reports = self.reports, []
        self.assertTrue(all(report.startswith(prefix) for report in taken))
        return taken

    def until(self, condition):
        def there():
            self.connection.running()  # reads what was reported
            return condition()

        with self.moved:
            self.assertTrue(self.moved.wait_for(there, 20))

    def dial(self, port=None):
        port = port or self.listener.getsockname()[1]
        self.dialled = fake_claude.Dialled("1", {"host": "127.0.0.1", "port": port})

    def accept(self):
        self.dial()
        peer, _ = self.listener.accept()
        peer.settimeout(20)
        self.addCleanup(peer.close)
        self.until(lambda: self.connection.up)
        return peer

    def test_either_direction_ends_by_itself(self):
        peer = self.accept()
        self.dialled.type(b"asked")
        self.dialled.end_input()
        self.assertEqual(peer.recv(100), b"asked")
        self.assertEqual(peer.recv(100), b"")
        peer.sendall(b"answered")
        self.until(lambda: self.connection.stdout == b"answered")
        self.assertFalse(self.connection.eof)
        peer.shutdown(socket.SHUT_WR)
        self.until(lambda: self.connection.status is not None)
        self.assertEqual((self.connection.eof, self.connection.ended()), (True, "a clean end"))
        self.assertFalse(self.connection.broken())

    def test_the_far_end_first(self):
        peer = self.accept()
        peer.shutdown(socket.SHUT_WR)
        self.until(lambda: self.connection.eof)
        self.assertEqual(self.connection.ended(), "still open")
        self.dialled.type(b"more")
        self.assertEqual(peer.recv(100), b"more")
        self.dialled.end_input()
        self.until(lambda: self.connection.status == 0)

    def test_a_write_that_fails_after_the_far_end_is_no_clean_end(self):
        peer = self.accept()
        peer.sendall(b"all of it")
        peer.shutdown(socket.SHUT_WR)
        self.until(lambda: self.connection.eof)
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        peer.close()

        deadline = time.monotonic() + 20
        while self.connection.running() and time.monotonic() < deadline:
            self.dialled.type(b"more")
            time.sleep(0.02)
        self.assertEqual(bytes(self.connection.stdout), b"all of it")
        self.assertTrue(self.connection.broken(), self.connection.ended())

    def test_a_reset_is_no_clean_end(self):
        peer = self.accept()
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        peer.close()
        self.until(lambda: self.connection.status is not None)
        self.assertEqual((self.connection.eof, self.connection.ended()), (False, "ECONNRESET"))
        self.assertTrue(self.connection.broken())

    def test_one_that_never_opened_says_why(self):
        port = self.listener.getsockname()[1]
        self.listener.close()
        self.dial(port)
        self.until(lambda: self.connection.status is not None)
        self.assertEqual((self.connection.up, self.connection.ended()), (False, "ECONNREFUSED"))
        self.assertFalse(self.connection.broken())

    def test_one_given_up_ends(self):
        self.accept()
        self.dialled.kill()
        self.until(lambda: self.connection.status is not None)


class CheckTests(unittest.TestCase):
    """What the checks themselves do when a server gives them trouble."""

    def clean_up(self, failure, *steps):
        notes = []
        with checks.cleaned_up(notes, *steps):
            if failure is not None:
                raise failure
        return notes

    def test_every_clean_up_step_runs_and_the_first_failure_is_the_one_read(self):
        ran = []

        def broken():
            ran.append("broken")
            raise CheckFailed("no way back")

        def whole():
            ran.append("whole")

        notes = []
        with self.assertRaisesRegex(CheckFailed, "the first"):
            with checks.cleaned_up(notes, broken, whole):
                raise CheckFailed("the first")
        self.assertEqual(ran, ["broken", "whole"])
        self.assertIn("no way back", notes[0])
        # With nothing before it, or a skip, the clean-up's failure is the check's.
        for before in (None, CheckSkipped("not here")):
            with self.assertRaisesRegex(CheckFailed, "no way back"):
                self.clean_up(before, broken, whole)
        with self.assertRaises(CheckSkipped):
            self.clean_up(CheckSkipped("not here"), whole)
        self.assertEqual(self.clean_up(None, whole), [])

    def reach(self, **options):
        r = checks.Reach.__new__(checks.Reach)
        r.run = types.SimpleNamespace(options=types.SimpleNamespace(**options))
        r.ends, r.retired, r.connections, r.given_up = {}, [], [], 0
        return r

    def test_a_client_that_left_is_still_read_for_faults(self):
        r = self.reach()
        client = mock.Mock(events=[])
        end = r.ends[client] = reach.ReachEnd(client)
        end.faults.append("stream 1: offset 5 after 0 payload bytes")
        r.leave(client, crash=True)
        client.abort.assert_called_once()
        self.assertEqual(r.ends, {})
        with self.assertRaisesRegex(CheckFailed, "offset 5"):
            checks.check_faults(r, [])

    @staticmethod
    def said(*reasons):
        return [{"ready": reason == "", "reason": reason} for reason in reasons]

    def test_a_reason_is_one_of_the_list_and_empty_beside_ready_alone(self):
        listed = self.said("off", "starting", "", "failed", "unavailable")
        self.assertIsNone(checks.reason_fault(listed))
        # What an event leaves out is as it was.
        self.assertIsNone(checks.reason_fault([*self.said("off"), {"streams": 1}]))
        for wrong in (
            [{"ready": False, "reason": ""}],
            [{"ready": False, "reason": "waiting"}],
            [{"ready": False}],
            [{"ready": True, "reason": "starting"}],
            [*self.said("starting"), {"ready": True}],
        ):
            self.assertIn("with the reason", checks.reason_fault(wrong) or "")

    def test_a_session_is_starting_or_failed_and_nothing_else_until_it_is_ready(self):
        for reasons in (
            ("starting", ""),
            ("off", "starting", ""),
            ("",),
            ("starting", "", "failed"),
            ("starting", "failed", ""),
            ("failed", "starting", ""),
        ):
            self.assertIsNone(checks.coming_up_fault(self.said(*reasons)), reasons)
        for reasons, fault in (
            (("off", ""), "never `starting`"),
            (("failed", ""), "never `starting`"),
            (("starting", "off", ""), "something else"),
            (("starting", "unavailable", ""), "something else"),
            (("starting", "off", "starting", ""), "something else"),
            (("starting", "failed"), "never said `ready: true`"),
            ((), "never said `ready: true`"),
        ):
            self.assertIn(fault, checks.coming_up_fault(self.said(*reasons)) or "", reasons)

    def test_a_session_that_was_ready_is_starting_on_its_way_back(self):
        for reasons in (
            ("", "starting", "off", "starting", ""),
            ("off", "starting", "off", "starting", ""),
            ("off", "starting", ""),
            ("", "starting", ""),
            ("", "", "starting", "failed", ""),
        ):
            self.assertIsNone(checks.coming_back_fault(self.said(*reasons)), reasons)
        # What an event leaves out is as it was.
        partial = [*self.said(""), {"streams": 1}, *self.said("starting", "")]
        self.assertIsNone(checks.coming_back_fault(partial))
        for reasons in (("", "off", ""), ("off", ""), ("", ""), ("", "starting", "off", "")):
            self.assertIn("never `starting`", checks.coming_back_fault(self.said(*reasons)) or "", reasons)

    def test_every_client_s_events_are_read_for_their_reasons(self):
        r = self.reach()
        client = mock.Mock(events=[], device="kit")
        r.ends[client] = reach.ReachEnd(client)
        for pty, reason in ((1, "off"), (2, "tired")):
            fields = {"pty": pty, "ready": False, "reason": reason}
            client.events.append(types.SimpleNamespace(type="reach", fields=fields, get=fields.get))
        with self.assertRaisesRegex(CheckFailed, "kit, pty 2: .*tired"):
            checks.check_faults(r, [])

    def test_only_a_reset_is_a_cut_connection(self):
        r = self.reach()
        r.until = lambda condition, _timeout: condition()

        def connection(status, eof=False):
            made = probe.Connection(mock.Mock(take=lambda _prefix: []), "1")
            made.status, made.eof = status, eof
            return made

        for status in (errno.ECONNRESET, errno.EPIPE):
            r.is_reset(connection(status), "cut")
        # The end of a stream whose program goes on sending is one all the same.
        for made, saw in (
            (connection(None, eof=True), "an end of stream"),
            (connection(0, eof=True), "an end of stream"),
            (connection(None), "still open"),
            (connection(errno.ETIMEDOUT), "ETIMEDOUT"),
        ):
            with self.assertRaisesRegex(CheckFailed, f"refused.*{saw}.*expected a reset"):
                r.is_reset(made, "refused")

    def test_a_program_that_only_reads_may_see_an_end_or_a_reset_and_not_nothing(self):
        def cut(*reports):
            """The check, on a server whose program reports *reports* of each cut."""
            r = self.reach()
            r.a, r.s, notes = mock.Mock(), mock.Mock(pty=2), []
            r.ends[r.a] = mock.Mock()
            r.until = lambda condition, _timeout: condition()
            r.reset = r.expect = r.ends_with = lambda *_args, **_fields: None

            def connect(_host):
                said = [f"p 1 {report}" for report in reports]
                take = mock.Mock(side_effect=lambda _prefix: [said.pop(0)] if said else [])
                connection = probe.Connection(mock.Mock(take=take), "1")
                connection.wait_stdout = lambda _wanted: True
                return connection, mock.Mock(eof=True)

            r.connect = connect
            checks.check_cut_while_reading(r, notes)
            return " ".join(notes)

        self.assertEqual(cut("eof", "end 0").count("an end"), 2)
        self.assertEqual(cut(f"end {errno.ECONNRESET}").count("a reset"), 2)
        with self.assertRaisesRegex(CheckFailed, "neither a reset nor an end.*still open"):
            cut()
        with self.assertRaisesRegex(CheckFailed, "neither a reset nor an end.*ETIMEDOUT"):
            cut(f"end {errno.ETIMEDOUT}")

    def test_a_program_that_goes_on_sending_has_to_be_told_of_the_cut(self):
        def cut(*after):
            """The check, on a server whose program reports *after* once it
            has read the answer, its end, and written again."""
            r = self.reach()
            r.a, r.s = mock.Mock(), mock.Mock(pty=2)
            r.ends[r.a] = mock.Mock()
            r.until = lambda condition, _timeout: condition()
            r.reset = r.expect = r.ends_with = lambda *_args, **_fields: None

            def connect(_host):
                said = ["p 1 up", f"p 1 out {b'all of the answer'.hex()}", "p 1 eof"]

                def take(_prefix):
                    taken = said[:]
                    said.clear()
                    return taken

                connection = probe.Connection(mock.Mock(take=take), "1")
                connection.wait_eof = lambda: connection.running() and connection.eof
                connection.type = lambda _data: said.extend(f"p 1 {report}" for report in after)
                return connection, mock.Mock()

            r.connect = connect
            with mock.patch.object(checks, "EVENT_S", 0.05):
                checks.check_cut_while_writing(r, [])

        for broken in (errno.EPIPE, errno.ECONNRESET):
            cut(f"end {broken}")
        with self.assertRaisesRegex(CheckFailed, "still sending.*still open"):
            cut()
        with self.assertRaisesRegex(CheckFailed, "still sending.*a clean end"):
            cut("end 0")

    def test_a_connection_no_program_made_fails(self):
        r = self.reach()
        client = mock.Mock(events=[], device="kit")
        end = r.ends[client] = reach.ReachEnd(client)
        event = types.SimpleNamespace(fields={"kind": "tcp", "host": "192.0.2.10"})
        stream = reach.Stream(1, 2, "tcp", [], event, None, "192.0.2.10", 80)
        end.streams.append(stream)
        with self.assertRaisesRegex(CheckFailed, "no program made.*192.0.2.10"):
            checks.check_faults(r, [])
        r.connections.append(stream)
        checks.check_faults(r, [])

    def test_a_server_that_cannot_route_is_skipped_check_by_check_with_its_reason(self):
        client = mock.Mock()
        client.call.return_value = apiclient.Reply(ok=True, fields={"reach": "no pasta here"})
        skipped = []
        reporter = types.SimpleNamespace(skip=lambda name, reason: skipped.append((name, reason)))
        with mock.patch.object(checks, "Reach") as made:
            checks.run_connections(types.SimpleNamespace(reporter=reporter), client)
        made.assert_not_called()
        self.assertEqual([name for name, _ in skipped], [name for name, _ in checks.CONNECTION_CHECKS])
        self.assertTrue(all("no pasta here" in reason for _, reason in skipped))
        client.call.return_value = apiclient.Reply(ok=True, fields={"reach": "available"})
        self.assertIsNone(checks.need_routing(client))

    def test_a_server_without_reach_shell_is_asked_for_none(self):
        r = self.reach()
        r.run.need, r.p = mock.Mock(), P
        r.a = mock.Mock()
        r.run.claims = lambda cap: cap != "reach-shell"
        for check in (checks.check_shell_refused, checks.check_shell_in_network):
            with self.assertRaisesRegex(CheckSkipped, "no `reach-shell`"):
                check(r, [])
        r.a.call.assert_not_called()

    def test_an_ordinary_shell_in_place_of_a_refusal_fails_and_is_closed(self):
        """And so does a refusal that left a pty behind, or is another's."""
        r = self.reach()
        r.run.cwd = "/tmp"

        def asked(reply, *counts):
            left = list(counts)

            def call(name, **_fields):
                if name == "spawn":
                    return reply
                return apiclient.Reply(ok=True, fields={"ptys": left.pop(0) if left else None})

            r.a = mock.Mock()
            r.a.call.side_effect = call
            checks._no_network_shell(r, "a shell", handle="h")

        refused = apiclient.Reply(ok=False, error="refused", msgid="no")
        asked(refused, 3, 3)
        with self.assertRaisesRegex(CheckFailed, "counts 4 ptys, 3 before"):
            asked(refused, 3, 4)
        with self.assertRaises(CheckFailed):
            asked(apiclient.Reply(ok=False, error="failed", msgid="no"), 3, 3)
        with self.assertRaisesRegex(CheckFailed, "a shell was started"):
            asked(apiclient.Reply(ok=True, fields={"pty": 9}), 3)
        r.a.call.assert_called_with("close", pty=9, mode="kill")

    def test_what_a_shell_s_events_say_of_its_network(self):
        said = ((4, "joined"), (4, "joined"), (5, None), (4, "ended"), (4, "joined"))
        events = [types.SimpleNamespace(type="reach", get={}.get)]
        for pty, where in said:
            events.append(types.SimpleNamespace(type="pty", get={"pty": pty, "reach": where}.get))
        client = types.SimpleNamespace(events=events)
        self.assertEqual(checks._shell_says(client, 4), ["joined", "ended", "joined"])
        self.assertEqual(checks._shell_says(client, 4, since=4), ["ended", "joined"])
        self.assertEqual(checks._shell_says(client, 5), [None])

    def test_no_program_to_ask_with_is_a_skip_unless_it_was_promised(self):
        for promised, outcome in ((False, CheckSkipped), (True, CheckFailed)):
            r = self.reach(collins_client=promised)
            r.a, r.typist = mock.Mock(), None
            r.s = mock.Mock(pty=1)
            with mock.patch.object(checks, "Probe") as made:
                made.return_value.which.return_value = ""
                with self.assertRaisesRegex(outcome, "collins-client"):
                    checks.start_probe(r, [])

    def test_a_required_cap_that_is_not_listed_fails(self):
        options = main.parse(["/nowhere", "--require-cap", "reach", "--require-cap", "reach-exec"])
        listed = {"reach"}
        run = types.SimpleNamespace(options=options, claims=lambda cap: cap in listed)
        with self.assertRaisesRegex(CheckFailed, "no `reach-exec`"):
            main.check_required(run, [])
        listed.add("reach-exec")
        main.check_required(run, [])
        self.assertEqual(main.parse(["/nowhere"]).require_caps, [])


class WireTests(unittest.TestCase):
    def test_a_replaced_reach_channel_is_closed_with_the_client_and_not_before(self):
        client = apiclient.Client("/nowhere")
        with (
            mock.patch.object(apiclient, "Connection") as made,
            mock.patch.object(client, "call_on", return_value=apiclient.Reply(ok=True)),
        ):
            made.side_effect = lambda *_: mock.Mock()
            client.open_reach()
            first = client.reach
            client.open_reach()
        first.close.assert_not_called()
        client.close()
        first.close.assert_called_once()

    def test_an_abort_while_a_frame_is_being_sent_is_a_closed_connection(self):
        """The reader answers a ping or a close as the kit's own thread
        aborts: `Closed`, which the reader expects, not an AttributeError."""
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
