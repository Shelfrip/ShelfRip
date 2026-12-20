"""HTTP service binding, release discovery and restart entry points."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import desktop_lifecycle
import updates
import web


class WebServices(unittest.TestCase):
    def services(self, label):
        lifecycle = SimpleNamespace(ripper=Mock())
        lifecycle.ripper.state.return_value = {'drives': [label]}
        return web.WebServices(
            library=web.library_browser.Inventory(), lifecycle=lifecycle, report={}, update={}, boot=label,
            read_config=Mock(return_value={}), settings_view=Mock(return_value={'label': label}),
            save_settings=Mock(), build_report=Mock(), setup_check=Mock(),
            make_problem_report=Mock(), install_update=Mock(), dismiss_damaged=Mock())

    def test_handlers_use_their_own_services(self):
        states = [self.services(label) for label in ('first', 'second')]
        handlers = [object.__new__(web.make_handler(services)) for services in states]
        for services, handler in zip(states, handlers):
            label = services.boot
            handler.path, handler.headers, handler.send = '/api/drives', {}, Mock()
            handler.do_GET()
            handler.send.assert_called_once_with(200, {'drives': [label], 'boot': label})
            handler.path, handler.body = '/api/settings', lambda: {'values': {'sounds': False}}
            handler.send.reset_mock()
            handler.do_POST()
            services.save_settings.assert_called_once_with({'sounds': False})
            handler.send.assert_called_once_with(200, {'ok': True, 'label': label})

    def test_track_selection_routes_forward_options(self):
        options = {'keep_audio_languages': 'eng'}
        for action, target in (('track_preview', 'update_track_options'), ('choose', 'choose')):
            with self.subTest(action=action):
                services = self.services('tracks')
                handler = object.__new__(web.make_handler(services))
                handler.path, handler.headers, handler.send = '/api/rip', {}, Mock()
                handler.body = lambda: {'action': action, 'device': 'fixture', 'ids': [1], 'track_options': options}
                with patch.object(web.rip_all, target, return_value=True) as update:
                    handler.do_POST()
                if action == 'choose':
                    update.assert_called_once_with('fixture', [1], options)
                else:
                    update.assert_called_once_with('fixture', options)
                self.assertTrue(handler.send.call_args.args[1]['ok'])
                services.lifecycle.ripper.wake.set.assert_called_once()

    def test_done_button_dismisses_damaged_disc(self):
        services = self.services('damaged')
        handler = object.__new__(web.make_handler(services))
        handler.path, handler.headers, handler.send = '/api/rip', {}, Mock()
        handler.body = lambda: {'action': 'dismiss_damaged', 'label': 'GILMORE_GIRLS_S1_US_D4'}
        handler.do_POST()
        services.dismiss_damaged.assert_called_once_with('GILMORE_GIRLS_S1_US_D4')
        handler.send.assert_called_once_with(200, {'ok': True})

    def test_invalid_track_settings_do_not_write_config(self):
        import settings
        with patch.object(settings, 'read_config', return_value={}), \
                patch.object(settings.paths, 'write_config') as write:
            with self.assertRaises(ValueError):
                settings.save_values({'keep_audio_languages': 'none'})
            write.assert_not_called()

    def test_server_routes_stop_request_to_its_lifecycle(self):
        lifecycle = SimpleNamespace(stop_requested=False, quit_app=Mock())
        with patch.object(web.socket, 'getfqdn', side_effect=AssertionError('loopback bind must not resolve DNS')):
            server = web.Server(('127.0.0.1', 0), web.make_handler(self.services('test')), lifecycle)
        try:
            server.service_actions()
            lifecycle.quit_app.assert_not_called()
            lifecycle.stop_requested = True
            server.service_actions()
            lifecycle.quit_app.assert_called_once_with(ask=False)
        finally:
            server.server_close()

    def test_release_discovery_uses_repository_and_supplied_state(self):
        release = {'tag_name': 'v99.0.0', 'html_url': 'https://github.com/Shelfrip/ShelfRip/releases/tag/v99.0.0',
                   'assets': [{'name': 'Shelfrip Setup.exe', 'size': 12,
                               'browser_download_url': 'https://github.com/Shelfrip/ShelfRip/releases/download/v99.0.0/setup.exe'}]}
        state = {}
        with patch.object(updates.paths, 'UPDATE_REPO', 'Shelfrip/ShelfRip'), \
                patch.object(updates.sys, 'platform', 'win32'), \
                patch.object(updates.os, 'name', 'nt'), \
                patch.object(updates, 'installed_copy', return_value=True), \
                patch.object(updates.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(release).encode())) as fetch:
            updates.check_update({}, state)
        self.assertEqual(fetch.call_args.args[0].full_url, 'https://api.github.com/repos/Shelfrip/ShelfRip/releases/latest')
        self.assertEqual(state['latest'], '99.0.0')
        self.assertTrue(state['can_install'])
        self.assertEqual(state['size'], 12)

    def test_restart_executes_application_entry_on_same_port(self):
        import linux_window
        entry = TMP / 'app.py'
        for platform in ('linux', 'darwin'):
            with self.subTest(platform=platform):
                lifecycle = desktop_lifecycle.Lifecycle(SimpleNamespace(PORT=8769), entry)
                with patch.object(lifecycle, '_confirm_exit', return_value=True), \
                        patch.object(lifecycle, 'stop_work') as stop, \
                        patch.object(desktop_lifecycle.sys, 'platform', platform), \
                        patch.object(desktop_lifecycle.sys, 'argv', [str(entry), '--background', '--port=8765']), \
                        patch.object(desktop_lifecycle.os, 'execv') as execute, \
                        patch.object(lifecycle, 'quit_app', side_effect=AssertionError('restart must exec')), \
                        patch.object(linux_window, 'close') as close:
                    lifecycle.restart_app()
                stop.assert_called_once()
                self.assertEqual(execute.call_args.args[1], [sys.executable, str(entry), '--background', '--port=8769'])
                self.assertEqual(close.call_count, 1 if platform == 'linux' else 0)


if __name__ == '__main__':
    unittest.main()
