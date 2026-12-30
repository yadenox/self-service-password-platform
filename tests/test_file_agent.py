import os
import socket
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from apps.control.file_config import exchange


@skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0, 'Host file permissions require isolated Linux root')
class HostFileTests(TestCase):
    def setUp(self):
        from deploy.restart import file_agent

        self.module = file_agent
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'config.yaml'
        self.old = b'# heading\r\none: "value"\r\n'
        self.path.write_bytes(self.old)
        self.path.chmod(0o640)
        self.enterContext(patch.object(file_agent, 'check_directory'))
        self.agent = file_agent.FileAgent(self.path, ['/bin/false'])
        self.addCleanup(self.agent.stop)
        self.revision = self.agent.process({'action': 'read'})['revision']

    def test_socket_read_backup_and_no_path_input(self):
        import threading
        path = str(self.path.parent / 'control.sock')
        with socket.socket(socket.AF_UNIX) as listener, patch.dict(os.environ, SSPP_RESTART_SOCKET=path):
            listener.bind(path)
            listener.listen()
            listener.settimeout(4)
            worker = threading.Thread(target=lambda: self.agent.handle(listener.accept()[0]))
            worker.start()
            self.assertEqual(exchange('read')['text'].encode(), self.old)
            worker.join()
        for _ in range(22):
            self.agent.process({'action': 'backup', 'revision': self.revision})
        self.assertEqual(len(self.agent.backups()), 20)
        for path in self.agent.backups():
            self.assertEqual(path.read_bytes(), self.old)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn('error', self.agent.process({'action': 'history', 'name': '../config.yaml'}))

    def apply(self, results):
        with patch.object(self.agent, 'step', side_effect=results), patch('time.sleep'):
            self.agent.process({'action': 'apply', 'revision': self.revision, 'text': 'one: 2\n'})
            self.agent.stop()
        return self.agent.job['state']

    def test_success_atomic_and_stale_conflict(self):
        old_inode = self.path.stat().st_ino
        self.assertEqual(self.apply([True, True]), 'succeeded')
        self.assertNotEqual(old_inode, self.path.stat().st_ino)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.agent.backups()[0].read_bytes(), self.old)
        self.assertEqual(self.agent.process({'action': 'apply', 'revision': self.revision, 'text': 'old'}),
                         {'error': 'conflict'})
        self.assertEqual(self.path.read_text(), 'one: 2\n')

    def test_bad_health_restores_exact_bytes(self):
        self.assertEqual(self.apply([True, False, True, True]), 'restored')
        self.assertEqual(self.path.read_bytes(), self.old)

    def test_double_restart_failure_is_not_success(self):
        self.assertEqual(self.apply([False, False]), 'failed')
        self.assertEqual(self.path.read_bytes(), self.old)

    def test_interruption_does_not_clobber_external_change(self):
        self.assertEqual(self.apply([True, True]), 'succeeded')
        self.agent.remember('applying')
        self.path.write_bytes(b'one: 3')
        recovered = self.module.FileAgent(self.path, ['/bin/false'])
        recovered.recover()
        recovered.stop()
        self.assertEqual(recovered.job['state'], 'conflict')
        self.assertEqual(self.path.read_bytes(), b'one: 3')

    def test_interrupted_recovery_without_backup_stops_and_releases_busy_state(self):
        self.assertEqual(self.apply([True, True]), 'succeeded')
        self.agent.remember('applying')
        self.agent.backups()[0].unlink()
        recovered = self.module.FileAgent(self.path, ['/bin/false'])
        with patch.object(recovered, 'restart') as restart:
            recovered.recover()
            recovered.stop()
        restart.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b'one: 2\n')
        self.assertEqual(recovered.job['state'], 'failed')
        reopened = self.module.FileAgent(self.path, ['/bin/false'])
        self.assertEqual(reopened.job['state'], 'failed')
        revision = reopened.process({'action': 'read'})['revision']
        self.assertIn('backup', reopened.process({'action': 'backup', 'revision': revision}))
