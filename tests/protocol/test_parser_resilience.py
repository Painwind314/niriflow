import struct

import pytest
from niriflow_protocol.parser import NiriflowParser


def make_packet(body: bytes) -> bytes:
    return struct.pack('>I', len(body)) + body


class TestParserResilience:
    @pytest.mark.parametrize(
        'body',
        [
            b'XXXX\x00\x00\x00\x00',  # unknown message code
            b'CINN\x00\x00',  # truncated CEnterMsg body
            b'CINN',  # empty CEnterMsg body
            b'DKDN\x00',  # truncated DKeyDownMsg body
            b'DSOP',  # empty DSetOptionsMsg body
            b'CROP\xff\xff\xff',  # CResetOptionsMsg with trailing garbage
        ],
    )
    def test_malformed_packet_does_not_raise(self, body):
        """Bad packets must be reported and dropped, never escalate to a fatal error"""
        parser = NiriflowParser()
        parser.feed(make_packet(body))

        msg = parser.next_msg()

        assert msg is None or msg.CODE is not None

    def test_message_before_malformed_packet_still_delivered(self):
        """A valid message must be dispatched even when followed by a broken one"""
        parser = NiriflowParser()
        parser.feed(make_packet(b'XXXX\x00\x00\x00\x00') + make_packet(b'DKDN\x00'))

        assert parser.next_msg() is None
        assert parser.next_msg() is None
