"""Offline tests for heartbeat framing, parameter-set detection and DRW reorder."""
from __future__ import annotations

import random
import struct

from Crypto.Cipher import AES

from baseus_bridge import protocol as P


class TestHeartbeat:
    def test_layout(self):
        h = P.build_heartbeat()
        assert len(h) == 24
        assert struct.unpack_from("<I", h, 0)[0] == P.MAGIC_TO_DEV
        assert h[4] == 0x10
        assert h[5] == 0xE0
        assert struct.unpack_from("<H", h, 12)[0] == 0  # no payload
        assert struct.unpack_from("<H", h, 14)[0] == P.CMD_HEARTBEAT


def _stream(key, n_frames=120):
    """Build an encrypted XM A/V byte stream and the frames it carries."""
    rnd = random.Random(1)
    frames, stream = [], bytearray()
    for fn in range(n_frames):
        start = b"\x00\x00\x00\x01\x27" if fn % 25 == 0 else b"\x00\x00\x00\x01\x21"
        nal = start + bytes(rnd.randrange(256) for _ in range(rnd.randrange(300, 6000)))
        frames.append(nal)
        pad = 16 - len(nal) % 16
        blob = AES.new(key, AES.MODE_ECB).encrypt(nal + bytes([pad]) * pad)
        parts = [blob[i:i + 1000] for i in range(0, len(blob), 1000)]
        for i, part in enumerate(parts, 1):
            h = bytearray(24)
            h[0:4] = struct.pack("<I", P.MAGIC_TO_APP)
            h[4], h[5] = 0x11, 1 if fn % 25 == 0 else 2
            struct.pack_into("<HHHH", h, 6, fn, len(parts), i, len(part))
            stream += h + part
    return frames, bytes(stream)


class TestDrwReorder:
    def setup_method(self):
        self.key = P.aes_key("secret")
        self.frames, stream = _stream(self.key)
        start = 0xFFA0  # cross the 16-bit index wrap
        self.pkts = [((start + i) & 0xFFFF, stream[o:o + 1024])
                     for i, o in enumerate(range(0, len(stream), 1024))]

    def _run(self, pkts):
        reorder, reasm, out = P.DrwReorder(), P.VideoReassembler(self.key), []
        for idx, chunk in pkts:
            for data in reorder.feed(idx, chunk):
                out.extend(reasm.feed(data))
        return out, reorder

    def test_duplicates_and_swaps_are_repaired(self):
        rnd = random.Random(2)
        noisy = []
        for p in self.pkts:
            noisy.append(p)
            if rnd.random() < 0.1:
                noisy.append(p)  # retransmit
        for i in range(1, len(noisy) - 1):  # keep the first packet first
            if rnd.random() < 0.1:
                noisy[i], noisy[i + 1] = noisy[i + 1], noisy[i]
        out, reorder = self._run(noisy)
        assert out == self.frames
        assert reorder.dups > 0
        assert reorder.gaps == 0

    def test_lost_packet_is_skipped(self):
        out, reorder = self._run(self.pkts[:200] + self.pkts[201:])
        assert reorder.gaps == 1
        assert len(out) >= len(self.frames) - 2
        assert len(out) < len(self.frames)

    def test_far_ahead_index_resyncs(self):
        reorder = P.DrwReorder()
        assert reorder.feed(0, b"a") == [b"a"]
        assert reorder.feed(P.DrwReorder.WINDOW + 1, b"b") == [b"b"]
        assert reorder.expected == P.DrwReorder.WINDOW + 2

    def test_counter_reset_resyncs_after_max_stale(self):
        reorder = P.DrwReorder()
        assert reorder.feed(1000, b"a") == [b"a"]
        for _ in range(P.DrwReorder.MAX_STALE - 1):
            assert reorder.feed(10, b"x") == []
        assert reorder.expected == 1001  # still waiting for the next real index
        assert reorder.feed(10, b"y") == [b"y"]  # 256th stale packet: resync
        assert reorder.expected == 11


class TestDetectParamSet:
    def test_h264_sps(self):
        assert P.detect_param_set(b"\x00\x00\x00\x01\x67\x42\x00\x1e") == "h264"
        assert P.detect_param_set(b"\x00\x00\x00\x01\x27\x42\x00\x1e") == "h264"

    def test_h264_aud_prefix(self):
        frame = b"\x00\x00\x00\x01\x09\x10\x00\x00\x00\x01\x67\x42\x00\x1e"
        assert P.detect_param_set(frame) == "h264"

    def test_hevc_vps(self):
        assert P.detect_param_set(b"\x00\x00\x00\x01\x40\x01\x0c\x01") == "hevc"

    def test_p_slice_is_not_a_param_set(self):
        assert P.detect_param_set(b"\x00\x00\x00\x01\x41\x9a\x00") is None


class TestVideoReassembler:
    def test_starts_on_sps_and_records_codec(self):
        key = P.aes_key("secret")
        reasm = P.VideoReassembler(key)

        def frame(payload):
            pad = 16 - len(payload) % 16
            blob = AES.new(key, AES.MODE_ECB).encrypt(payload + bytes([pad]) * pad)
            h = bytearray(24)
            h[0:4] = struct.pack("<I", P.MAGIC_TO_APP)
            h[4], h[5] = 0x11, 1
            struct.pack_into("<HHHH", h, 6, 0, 1, 1, len(blob))
            return bytes(h) + blob

        p_frame = b"\x00\x00\x00\x01\x21" + b"\x11" * 20
        sps = b"\x00\x00\x00\x01\x67\x42\x00\x1e" + b"\x22" * 20
        assert list(reasm.feed(frame(p_frame))) == []      # no parameter set yet
        assert list(reasm.feed(frame(sps))) == [sps]
        assert reasm.codec == "h264"
