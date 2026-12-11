import errno
import unittest
from unittest.mock import patch

from scripts.build_incremental_candidates import tcp_prefilter


class CloudTcpPrefilterTests(unittest.TestCase):
    def setUp(self):
        self.proxy = {"name": "sample", "type": "vless", "server": "example.com", "port": 443}

    @patch("scripts.build_incremental_candidates.socket.create_connection")
    def test_successful_tcp_connection_is_kept(self, connect):
        connect.return_value.__enter__.return_value = object()
        self.assertEqual(tcp_prefilter(self.proxy)[0], "connected")
        connect.assert_called_once()

    @patch("scripts.build_incremental_candidates.socket.create_connection")
    def test_explicit_connection_refused_is_rejected(self, connect):
        connect.side_effect = ConnectionRefusedError(errno.ECONNREFUSED, "refused")
        self.assertEqual(tcp_prefilter(self.proxy), ("rejected", "tcp_connection_refused"))
        connect.assert_called_once()

    @patch("scripts.build_incremental_candidates.socket.create_connection")
    def test_timeout_is_preserved_without_retry(self, connect):
        connect.side_effect = TimeoutError("timed out")
        self.assertEqual(tcp_prefilter(self.proxy)[0], "preserved")
        connect.assert_called_once()

    @patch("scripts.build_incremental_candidates.socket.create_connection")
    def test_other_network_error_is_preserved(self, connect):
        connect.side_effect = OSError(errno.ENETUNREACH, "network unreachable")
        self.assertEqual(tcp_prefilter(self.proxy)[0], "preserved")
        connect.assert_called_once()

    @patch("scripts.build_incremental_candidates.socket.create_connection")
    def test_hysteria2_skips_tcp(self, connect):
        proxy = dict(self.proxy, type="hysteria2")
        self.assertEqual(tcp_prefilter(proxy), ("skipped", "udp_quic"))
        connect.assert_not_called()

    @patch("scripts.build_incremental_candidates.socket.create_connection")
    def test_quic_network_skips_tcp(self, connect):
        proxy = dict(self.proxy, network="quic")
        self.assertEqual(tcp_prefilter(proxy), ("skipped", "udp_quic"))
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
