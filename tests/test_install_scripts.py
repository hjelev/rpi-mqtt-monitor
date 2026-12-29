"""Tests for install.sh and remote_install.sh. Run with: python -m unittest discover tests

Nothing is installed or removed: single functions are run in a temporary folder, and
sudo, crontab, systemctl and git are replaced by a stub that only logs its call."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

# Defines the named functions of a script without running the script itself.
LOAD = r'''
load() { local script="$1" name; shift
    for name in "$@"; do eval "$(sed -n "/^${name}() {/,/^}/p" "$script")"; done; }
'''


@unittest.skipIf(shutil.which('bash') is None, "bash not installed")
class ScriptTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)

    def bash(self, script, *args, **kwargs):
        return subprocess.run(['bash', '-c', LOAD + script, 'bash'] + list(args), cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=30, **kwargs)


class ConfigPromptTests(ScriptTestCase):
    def configure(self, function, answers):
        os.makedirs(os.path.join(self.tmp, 'src'), exist_ok=True)
        path = os.path.join(self.tmp, 'src', 'config.py')
        shutil.copy(os.path.join(ROOT, 'src', 'config.py.example'), path)
        result = self.bash(
            'load "$1/install.sh" sed_escape set_config_text mqtt_configuration hass_api_configuration\n'
            'ask() { :; }; printm() { :; }; print_info() { :; }; print_green() { :; }\n' + function,
            ROOT, input='\n'.join(answers) + '\n')
        self.assertEqual(result.returncode, 0, result.stdout)
        config = {}
        with open(path) as f:
            exec(f.read(), config)
        return config

    def mqtt(self, password='pw', user='me', port='', topic='', uns=''):
        return self.configure('mqtt_configuration', [
            'broker', user, password, 'n', 'n', port, topic, uns, 'n', 'n'])

    def test_password_is_saved_as_typed(self):
        for password in ('ab"cd', "ab'cd", 'ab\\cd', 'end\\', 'a\\"b', 'a|b&c/d#e$f`g', ' pad ', 'pässwörd'):
            with self.subTest(password=password):
                self.assertEqual(self.mqtt(password)['mqtt_password'], password)

    def test_answers_do_not_leak_into_other_settings(self):
        config = self.mqtt(password='x1883y', user='username1883', port='8883')
        self.assertEqual(config['mqtt_password'], 'x1883y')
        self.assertEqual(config['mqtt_user'], 'username1883')
        self.assertEqual(config['mqtt_port'], '8883')

    def test_defaults_and_topics(self):
        config = self.mqtt()
        self.assertEqual((config['mqtt_host'], config['mqtt_port'], config['mqtt_topic_prefix'],
                          config['mqtt_uns_structure']), ('broker', '1883', 'rpi-MQTT-monitor', ''))
        config = self.mqtt(topic='pi"s', uns='site\\a')
        self.assertEqual((config['mqtt_topic_prefix'], config['mqtt_uns_structure']),
                         ('pi"s', 'site\\a/'))

    def test_websocket_path(self):
        config = self.configure('mqtt_configuration', [
            'broker', 'me', 'pw', 'n', 'y', '/w"s', '', '', '', 'n', 'n'])
        self.assertEqual((config['mqtt_websocket_path'], config['mqtt_port']), ('/w"s', '9001'))

    def test_hass_api_settings(self):
        config = self.configure('hass_api_configuration', ['', 'to"k\\en'])
        self.assertEqual((config['hass_host'], config['hass_token']),
                         ('http://localhost:8123', 'to"k\\en'))


class UninstallTests(ScriptTestCase):
    def make_install(self, path):
        os.makedirs(os.path.join(path, 'src'))
        for name in ('install.sh', 'rpi-mqtt-monitor.service', os.path.join('src', 'rpi-cpu2mqtt.py')):
            open(os.path.join(path, name), 'w').close()

    def uninstall(self, folder):
        """Run the uninstaller from folder and answer no, so that it removes nothing
        whatever it thinks of the folder."""
        stubs = os.path.join(self.tmp, 'stubs')
        self.log = os.path.join(self.tmp, 'calls.log')
        os.makedirs(stubs)
        for name in ('sudo', 'crontab', 'systemctl', 'git'):
            stub = os.path.join(stubs, name)
            with open(stub, 'w') as f:
                f.write('#!/bin/sh\necho "$0 $*" >> "{}"\n'.format(self.log))
            os.chmod(stub, 0o755)
        script = shutil.copy(os.path.join(ROOT, 'remote_install.sh'), folder)
        env = dict(os.environ, PATH=stubs + os.pathsep + os.environ['PATH'])
        return subprocess.run(['bash', script, 'uninstall'], cwd=self.tmp, env=env, input='n\n',
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=30)

    def test_downloaded_copy_refuses_before_asking(self):
        folder = os.path.join(self.tmp, 'Downloads')
        os.makedirs(folder)
        result = self.uninstall(folder)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('nothing was removed', result.stdout)
        self.assertNotIn('Are you sure', result.stdout)
        self.assertFalse(os.path.exists(self.log))

    def test_installation_is_accepted_and_named_in_the_prompt(self):
        folder = os.path.join(self.tmp, 'rpi-mqtt-monitor')
        self.make_install(folder)
        result = self.uninstall(folder)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('This deletes ' + folder, result.stdout)
        self.assertIn('Uninstallation cancelled', result.stdout)
        self.assertFalse(os.path.exists(self.log))

    def test_home_folder_is_never_an_installation(self):
        self.make_install(os.path.join(self.tmp, 'home'))
        check = 'load "$1/remote_install.sh" is_install_dir; HOME="$2"; is_install_dir "$3"'
        home = os.path.join(self.tmp, 'home')
        self.assertEqual(self.bash(check, ROOT, '/nonexistent', home).returncode, 0)
        self.assertNotEqual(self.bash(check, ROOT, home, home).returncode, 0)

    def test_this_repository_is_an_installation(self):
        check = 'load "$1/remote_install.sh" is_install_dir; HOME=/nonexistent; is_install_dir "$1"'
        self.assertEqual(self.bash(check, ROOT).returncode, 0)


if __name__ == '__main__':
    unittest.main()
