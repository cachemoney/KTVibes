"""Unit tests for the Cloudflare Tunnel runner (ktvibes.tunnel)."""
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from ktvibes import tunnel


class FakePopen:
    def __init__(self, lines, returncode=0, on_start=None):
        self.stdout = io.StringIO(''.join(lines))
        self.returncode = returncode
        self._terminated = False
        if on_start:
            on_start(self)

    def poll(self):
        return self.returncode

    def terminate(self):
        self._terminated = True

    def kill(self):
        self._terminated = True

    def wait(self, timeout=None):
        return self.returncode


class TunnelTests(unittest.TestCase):
    def test_normalize_public_url(self):
        self.assertEqual(tunnel.normalize_public_url('https://abc-123.trycloudflare.com'), 'https://abc-123.trycloudflare.com/remote')
        self.assertEqual(tunnel.normalize_public_url('https://abc-123.trycloudflare.com/'), 'https://abc-123.trycloudflare.com/remote')
        self.assertEqual(tunnel.normalize_public_url('https://ktv.example.com/remote'), 'https://ktv.example.com/remote')
        self.assertEqual(tunnel.normalize_public_url('http://127.0.0.1:8765'), 'http://127.0.0.1:8765/remote')
        self.assertEqual(tunnel.normalize_public_url('ftp://example.com'), '')
        self.assertEqual(tunnel.normalize_public_url('not-a-url'), '')

    def test_build_command_quick_and_named_keeps_token_out_of_argv(self):
        quick_cmd, quick_env = tunnel.build_command('/usr/bin/cloudflared', 8765, None, None)
        self.assertEqual(quick_cmd, ['/usr/bin/cloudflared', 'tunnel', '--no-autoupdate', '--url', 'http://127.0.0.1:8765'])
        self.assertNotIn('TUNNEL_TOKEN', quick_env)

        named_cmd, named_env = tunnel.build_command('/usr/bin/cloudflared', 8765, 'secret-token-value', 'http2')
        self.assertEqual(named_cmd, ['/usr/bin/cloudflared', 'tunnel', '--no-autoupdate', '--protocol', 'http2', 'run'])
        self.assertNotIn('secret-token-value', ' '.join(named_cmd))
        self.assertEqual(named_env['TUNNEL_TOKEN'], 'secret-token-value')

    def test_write_and_clear_url_file_preserves_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            url_file = Path(temp) / 'nested' / 'remote-url'
            tunnel.write_url_file(url_file, 'https://one.trycloudflare.com/remote')
            self.assertEqual(url_file.read_text(encoding='utf-8').strip(), 'https://one.trycloudflare.com/remote')

            # Different value is left untouched when expected does not match.
            tunnel.clear_url_file(url_file, expected='https://other.trycloudflare.com/remote')
            self.assertTrue(url_file.exists())

            # Matching value is deleted cleanly.
            tunnel.clear_url_file(url_file, expected='https://one.trycloudflare.com/remote')
            self.assertFalse(url_file.exists())

    def test_missing_cloudflared_returns_127(self):
        with tempfile.TemporaryDirectory() as temp, patch('shutil.which', return_value=None):
            stderr = io.StringIO()
            with patch('sys.stderr', stderr):
                code = tunnel.run_tunnel(8765, Path(temp) / 'remote-url', cloudflared_bin='cloudflared-missing')
            self.assertEqual(code, 127)
            self.assertIn('not found', stderr.getvalue())

    def test_named_mode_requires_public_url(self):
        with tempfile.TemporaryDirectory() as temp, patch('shutil.which', return_value='/usr/bin/cloudflared'):
            stderr = io.StringIO()
            with patch('sys.stderr', stderr):
                code = tunnel.run_tunnel(8765, Path(temp) / 'remote-url', token='tok', public_url='')
            self.assertEqual(code, 2)
            self.assertIn('KTVIBES_TUNNEL_URL', stderr.getvalue())

    def test_quick_tunnel_writes_url_and_clears_on_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            url_file = Path(temp) / 'remote-url'
            observed = []

            class ObservingStdout(io.StringIO):
                def __iter__(self):
                    while True:
                        line = self.readline()
                        if not line:
                            break
                        yield line
                        if url_file.exists() and not observed:
                            observed.append(url_file.read_text(encoding='utf-8').strip())

            def fake_popen(cmd, **kwargs):
                proc = FakePopen([], returncode=0)
                proc.stdout = ObservingStdout(
                    'INF Requesting new quick Tunnel...\n'
                    'INF |  https://sing-along-test.trycloudflare.com  |\n'
                    'INF Registered tunnel connection\n'
                )
                self.assertIn('--url', cmd)
                self.assertIn('http://127.0.0.1:8765', cmd)
                return proc

            with patch('shutil.which', return_value='/usr/bin/cloudflared'), \
                 patch.object(subprocess, 'Popen', fake_popen), \
                 patch('sys.stdout', io.StringIO()):
                code = tunnel.run_tunnel(8765, url_file)

            self.assertEqual(code, 0)
            self.assertEqual(observed, ['https://sing-along-test.trycloudflare.com/remote'])
            self.assertFalse(url_file.exists())

    def test_named_tunnel_writes_public_url_on_registration_and_clears_on_exit(self):
        with tempfile.TemporaryDirectory() as temp:
            url_file = Path(temp) / 'remote-url'
            observed = []

            class ObservingStdout(io.StringIO):
                def __iter__(self):
                    while True:
                        line = self.readline()
                        if not line:
                            break
                        yield line
                        if url_file.exists() and not observed:
                            observed.append(url_file.read_text(encoding='utf-8').strip())

            def fake_popen(cmd, **kwargs):
                self.assertNotIn('tok-123', ' '.join(cmd))
                self.assertEqual(kwargs['env']['TUNNEL_TOKEN'], 'tok-123')
                proc = FakePopen([], returncode=0)
                proc.stdout = ObservingStdout(
                    'INF Starting tunnel\n'
                    'INF Registered tunnel connection connIndex=0\n'
                    'INF Done\n'
                )
                return proc

            with patch('shutil.which', return_value='/usr/bin/cloudflared'), \
                 patch.object(subprocess, 'Popen', fake_popen), \
                 patch('sys.stdout', io.StringIO()):
                code = tunnel.run_tunnel(8765, url_file, token='tok-123', public_url='https://ktv.example.com')

            self.assertEqual(code, 0)
            self.assertEqual(observed, ['https://ktv.example.com/remote'])
            self.assertFalse(url_file.exists())

    def test_main_run_dispatches_tunnel_subcommand(self):
        from ktvibes import main as app_main
        with patch('sys.argv', ['ktvibes', 'tunnel', '--port', '9001']), \
             patch.object(tunnel, 'main') as tunnel_main:
            app_main.run()
        tunnel_main.assert_called_once_with(['--port', '9001'])
